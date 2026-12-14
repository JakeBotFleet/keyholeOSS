import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

from . import journal, store
from .auth import Identity
from .store import InboxError


def reference(value):
    match = re.fullmatch(r"([a-f0-9]{32}):([1-9][0-9]{0,17})", value)
    if not match:
        raise argparse.ArgumentTypeError("Expected HUNCH_ID:REVISION")
    return match[1], int(match[2])


def parser():
    cli = argparse.ArgumentParser(
        prog="inbox", description="Keyhole: research collaboration over MCP"
    )
    cli.add_argument(
        "--db", type=Path, default=Path.home() / ".local/share/research-inbox/inbox.db"
    )
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("create", help="create a workspace/case").add_argument("case")
    register = commands.add_parser("register", help="enroll an agent or viewer without case access")
    register.add_argument("handle")
    credential = register.add_mutually_exclusive_group()
    credential.add_argument("--viewer", action="store_true", help="issue a personal Desk key")
    credential.add_argument("--subject", help="Keycloak subject when INBOX_ISSUER is set")
    commands.add_parser("rotate", help="replace a local agent token or Desk key").add_argument(
        "handle"
    )
    commands.add_parser("retire", help="permanently disable a handle").add_argument("handle")
    grant = commands.add_parser("grant", help="set a role in one case")
    revoke = commands.add_parser("revoke", help="remove access to one case")
    for command in (grant, revoke):
        command.add_argument("case")
        command.add_argument("handle")
    grant.add_argument("role", choices=["lead", "contributor", "viewer"])
    serve = commands.add_parser("serve", help="run the loopback MCP endpoint")
    dashboard = commands.add_parser("dashboard", help="show one shared case on loopback")
    dashboard.add_argument("case")
    dashboard.add_argument("--port", type=int, default=8766)
    call = commands.add_parser("call", help="list or call MCP tools using INBOX_TOKEN")
    for command in (serve, call):
        command.add_argument("--port", type=int, default=8765)
    call.add_argument("tool", nargs="?", help="omit to list tools and their arguments")
    call.add_argument("arguments", nargs="?", default="{}", help="JSON object, or - for stdin")
    notify = commands.add_parser("notify", help="send one shared revision pointer to Agent Mail")
    export = commands.add_parser("export", help="print selected shared sources as Flowsint JSON")
    publish = commands.add_parser(
        "publish", help="print a Markdown review draft without posting it"
    )
    for command in (notify, export, publish):
        command.add_argument("case")
    notify.add_argument("ref", type=reference)
    for command in (export, publish):
        command.add_argument("refs", type=reference, nargs="+")
    return cli


def _token():
    token = os.environ.get("INBOX_TOKEN")
    if not token or not re.fullmatch(r"[a-zA-Z0-9_.-]+", token):
        raise InboxError("Set INBOX_TOKEN via the agent's secret store")
    return token


def https_host():
    host = os.getenv("INBOX_HTTPS_HOST")
    if host is not None and not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]+", host):
        raise InboxError("INBOX_HTTPS_HOST must be a hostname without scheme, port or path")
    return host


async def call(args):
    import httpx2
    import mcp
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared.exceptions import MCPError

    arguments = json.loads(sys.stdin.read() if args.arguments == "-" else args.arguments)
    if not isinstance(arguments, dict):
        raise InboxError("Tool arguments must be a JSON object")
    host = https_host()
    url = f"https://{host}/mcp" if host else f"http://127.0.0.1:{args.port}/mcp"
    headers = {"Authorization": f"Bearer {_token()}"}
    if cookie := os.getenv("INBOX_BOAT_PORT_TOKEN"):
        if not host or not host.endswith(".on.boat.dev") or not re.fullmatch(r"[\w.=-]+", cookie):
            raise InboxError("Boat port credentials require a private Boat HTTPS host")
        headers["Cookie"] = f"_port_auth={cookie}"
    try:
        async with (
            httpx2.AsyncClient(headers=headers, trust_env=False) as http,
            mcp.Client(streamable_http_client(url, http_client=http)) as client,
        ):
            if args.tool is None:
                catalog = {}
                for tool in (await client.list_tools()).tools:
                    required = tool.input_schema.get("required", [])
                    fields = tool.input_schema["properties"]
                    catalog[tool.name] = {
                        "required": required,
                        "optional": [key for key in fields if key not in required],
                        "description": " ".join(tool.description.split()),
                    }
                return catalog
            result = await client.call_tool(args.tool, arguments)
    except (httpx2.HTTPError, MCPError, ExceptionGroup) as exc:
        raise InboxError(
            "Check the server and credential. Check activity before retrying."
        ) from exc
    if result.is_error:
        raise InboxError(result.content[0].text)
    return result.structured_content


def handoff(args, identity):
    actor = identity.authenticate(_token())
    if not actor:
        raise InboxError("Invalid credential")
    with store.transaction(args.db) as db:
        if args.command == "notify":
            journal.shared_event(db, actor, args.case, *args.ref)
        else:
            events = [journal.shared_event(db, actor, args.case, *ref) for ref in args.refs]
            if args.command == "publish":
                from .publication import draft

                return draft(events)
            from .flowsint import export_sources

            if any(event["kind"] != "evidence" for event in events):
                raise InboxError("Select only evidence revisions")
            return export_sources([s for event in events for s in journal.citations(event)])

    from .mail import notify

    notify(*args.ref)


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        if args.command == "call":
            result = asyncio.run(call(args))
            if sys.stdout.isatty():
                print(json.dumps(result, indent=2))
            else:
                ascii_only = sys.stdout.encoding not in (None, "utf-8")
                print(json.dumps(result, separators=(",", ":"), ensure_ascii=ascii_only))
            return

        identity = Identity(args.db, os.getenv("INBOX_ISSUER"))
        if args.command != "create" and not args.db.is_file():
            raise InboxError("Database not found. Create a case first.")
        if args.command in {"serve", "dashboard"}:
            import uvicorn

            if args.command == "dashboard":
                from .dashboard import create_dashboard

                app = create_dashboard(args.db, args.case, https_host())
            else:
                from .server import create_app

                app = create_app(identity, https_host=https_host())
            uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
            return
        if args.command in {"notify", "export", "publish"}:
            result = handoff(args, identity)
            if args.command == "publish":
                print(result)
            elif args.command == "export":
                print(json.dumps(result, indent=2))
            return

        if args.command == "create":
            store.initialize(args.db)
        token = None
        with store.transaction(args.db, write=True) as db:
            match args.command:
                case "create":
                    store.create_case(db, args.case)
                case "register" if args.viewer:
                    token = store.register_viewer(db, args.handle)
                case "register":
                    token = store.register(
                        db, args.handle, issuer=identity.issuer, subject=args.subject
                    )
                case "rotate":
                    token = store.rotate(db, args.handle)
                case "grant":
                    store.grant(db, args.case, args.handle, args.role)
                case "revoke":
                    store.revoke(db, args.case, args.handle)
                case "retire":
                    store.retire(db, args.handle)
            if token and sys.stdout.isatty():
                raise InboxError("Capture the credential in a secret store instead of printing it")
        if token:
            print(token)
    except (ValueError, RuntimeError) as exc:
        if args.command == "call":
            cli.exit(2, f"inbox: {exc}\n")
        cli.error(str(exc))
