"""Three scripted MCP clients investigate a fictional ferry route. No network or inference."""

import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx2
import mcp
from mcp.client.streamable_http import streamable_http_client

from research_inbox import journal, store
from research_inbox.auth import Identity
from research_inbox.server import create_app

CASE = "lab/harbor"
ROLES = {"lab/editor": "lead", "east/routes": "contributor", "west/history": "contributor"}


async def send(client, tool, **args):
    result = await client.call_tool(tool, args)
    if result.is_error:
        raise RuntimeError(result.content[0].text)
    return result.structured_content


async def ask(client, parent, *questions, audience="shared"):
    opened = await send(
        client,
        "propose",
        case=CASE,
        audience=audience,
        questions=[{"statement": q, "reason": why} for q, why in questions],
        parents=[{"id": parent["id"], "revision": parent["revision"]}] if parent else [],
    )
    return opened["hunches"]


async def note(client, target, kind, body, *sources):
    return await send(
        client,
        "contribute",
        id=target["id"],
        responds_to=target["revision"],
        kind=kind,
        body=body,
        sources=list(sources) or None,
    )


def citation(path, locator, quote):
    return {
        "url": f"https://example.org/{path}",
        "locator": locator,
        "quote": quote,
        "accessed": "2026-05-18",
    }


async def investigate(editor, routes, history):
    (root,) = await ask(editor, None, ("Who ended the night ferry?", "Check the council record."))
    challenge = await note(
        history, root, "challenge", "A missing departure need not mean cancellation."
    )
    revised = await send(
        editor,
        "change_hunch",
        id=root["id"],
        expected_revision=challenge["revision"],
        action="revise",
        statement="How did night service change at North Quay?",
        reason="Compare departures, stops and service dates before attributing a decision.",
    )
    old = citation("winter", "Winter timetable, p. 2", "North Quay 23:10")
    new = citation("summer", "Summer timetable, p. 3", "East Pier 23:10")
    comparison = await note(
        routes, revised, "evidence", "The same time appears at a different stop.", old, new
    )
    decision, funding = await ask(
        history,
        comparison,
        ("Who proposed the change?", "Look for minutes and earlier proposals."),
        ("Who paid for the new pier?", "Separate construction costs from operating grants."),
    )
    await asyncio.gather(
        note(routes, funding, "working", "Read the port budget."),
        note(history, funding, "working", "Compare grant awards."),
    )
    await ask(
        editor,
        funding,
        ("Which figures need another check?", "Private review."),
        audience="private",
    )
    late = await note(
        history, root, "negative_result", "No cancellation vote in the April minutes."
    )
    assert late["wording_change"]["revision"] == revised["revision"]
    await note(routes, decision, "handoff", "Check earlier notices for a temporary diversion.")

    (brief,) = await ask(
        history, None, ("Who runs the Harbor Forum?", "Check its founders and proposals.")
    )
    await note(history, brief, "working", "Read the founding charter.")
    board = await send(
        routes, "list_hunches", case=CASE, roots_only=True, participation="new_to_me"
    )
    (found,) = board["hunches"]
    assert found["id"] == brief["id"] and found["working"]
    launch = await note(
        routes,
        {"id": found["id"], "revision": found["question_revision"]},
        "evidence",
        "The forum lists a ferry cooperative as a founder.",
        citation("charter", "Founding charter, §1", "Founding member: East Pier Cooperative"),
    )
    (reports,) = await ask(
        history, launch, ("What did the cooperative publish?", "Find dated reports.")
    )
    trail = await send(routes, "trace_origins", id=reports["id"], revision=reports["revision"])
    assert trail["steps"][-1]["revision"] == launch["revision"]
    roots = await send(routes, "list_hunches", case=CASE, roots_only=True)
    for inquiry in roots["hunches"]:
        page = await send(routes, "explore_branch", id=inquiry["id"], limit=50)
        for item in page["hunches"]:
            workers = ", ".join(sorted(w["agent"] for w in item["working"]))
            print("    " * item["depth"] + item["statement"] + (f" [{workers}]" if workers else ""))
            if item["id"] == funding["id"]:
                assert len(item["working"]) == 2 and item["child_count"] == 0
    log = await send(routes, "activity", case=CASE, limit=50)
    assert not log["more"] and all(e["audience"] == "shared" for e in log["events"])
    print("\nShared history, in append order:")
    for event in log["events"]:
        print(f"{event['actor']:13} {event['kind']:15} {event['statement']}  {event['body']}")
        for source in journal.citations(event):
            print(f"    {source['locator']}: “{source['quote']}”  {source['url']}")


async def replay(path):
    store.initialize(path)
    with store.transaction(path, write=True) as db:
        store.create_case(db, CASE)
        tokens = [store.register(db, name) for name in ROLES]
        for name, role in ROLES.items():
            store.grant(db, CASE, name, role)
    app = create_app(Identity(path))
    async with app.router.lifespan_context(app), AsyncExitStack() as stack:
        clients = []
        for token in tokens:
            http = await stack.enter_async_context(
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app),
                    headers={"Authorization": f"Bearer {token}"},
                )
            )
            transport = streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http)
            clients.append(await stack.enter_async_context(mcp.Client(transport)))
        await investigate(*clients)


if __name__ == "__main__":
    print("Keyhole / Fictional harbor case\n")
    with TemporaryDirectory() as temp:
        asyncio.run(replay(Path(temp) / "demo.db"))
