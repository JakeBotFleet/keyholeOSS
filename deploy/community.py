"""Single-process community registration and agent service."""

import os
import re
import secrets
from collections import deque
from os.path import samestat
from pathlib import Path
from time import monotonic

from anyio import CapacityLimiter, to_thread
from pydantic import TypeAdapter, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route

from deploy import community_db, community_limits, community_mail
from deploy.community_db import CASE
from research_inbox import store
from research_inbox.auth import Identity
from research_inbox.server import create_app

BODY = TypeAdapter(dict[str, str])
AUTH_FIELDS = {
    "login": {"username", "password"},
    "register": {"username", "password", "email", "code"},
    "link": {"username", "password", "email", "code"},
    "reset": {"password", "email", "code"},
}


class CommunityIdentity(Identity):
    def authenticate(self, token):
        # Legacy credentials resume only after the operator verifies a mailbox.
        if handle := super().authenticate(token):
            with store.transaction(self.path) as db:
                if db.execute(
                    "SELECT 1 FROM community_members WHERE username=? AND email IS NOT NULL",
                    (handle.partition("/")[0],),
                ).fetchone():
                    return handle
        return None


def _slug(value, label, minimum):
    if len(value) < minimum or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}", value):
        raise HTTPException(
            400,
            f"{label} must be {minimum}–32 letters, digits, hyphens or underscores, "
            "starting with a letter or digit.",
        )
    return value.lower()


def create_community(path: Path, https_host: str | None = None, *, require_existing=False):
    from pwdlib import PasswordHash

    path = path.absolute()
    if require_existing or path.exists():
        community_db.prepare(path)
    else:
        community_db.initialize(path)
    original = path.stat()
    mcp = create_app(
        CommunityIdentity(path), https_host=https_host, check_write=community_limits.check_write
    )
    passwords = PasswordHash.recommended()
    dummy = passwords.hash(secrets.token_urlsafe(32))
    hashes = CapacityLimiter(2)
    attempts = deque()
    mail_key = secrets.token_bytes(32)

    def authenticate(request, action, username, email, data):
        password = data["password"]
        if action in {"login", "link"}:
            with store.transaction(path) as db:
                row = db.execute(
                    "SELECT password_hash, email, version FROM community_members WHERE username=?",
                    (username,),
                ).fetchone()
            if not passwords.verify(password, row[0] if row else dummy) or not row:
                raise HTTPException(401, "Incorrect username or password.")
            if action == "login" and row["email"] is None:
                return JSONResponse({"needsVerification": True})
            version = row["version"]
        else:
            encoded = passwords.hash(password)
            version = 1

        if action != "login":
            purpose = "reset" if action == "reset" else "register"
            with store.transaction(path, write=True) as db:
                if not community_mail.consume(db, email, purpose, data["code"], mail_key):
                    # Returning rather than raising commits the failed attempt.
                    return JSONResponse(
                        {
                            "error": "Invalid or expired code. Check the latest email or request a new code."
                        },
                        status_code=400,
                    )
                if action == "reset":
                    user = db.execute(
                        """UPDATE community_members SET password_hash=?, version=version+1
                           WHERE email=? RETURNING username""",
                        (encoded, email),
                    ).fetchone()
                    request.session.clear()
                    return JSONResponse({"username": user[0]})
                if action == "link":
                    linked = db.execute(
                        """UPDATE OR IGNORE community_members SET email=?
                           WHERE username=? AND version=? AND email IS NULL""",
                        (email, username, version),
                    )
                    if not linked.rowcount:
                        raise HTTPException(
                            409, "This account or address is already verified. Sign in again."
                        )
                elif not db.execute(
                    "INSERT OR IGNORE INTO community_members(username,password_hash,email) VALUES (?,?,?)",
                    (username, encoded, email),
                ).rowcount:
                    raise HTTPException(409, "That username is already taken.")

        verified = {"username": username, "version": version}
        response = profile(verified)
        request.session.update(verified)
        return response

    def member(session, db):
        username = session.get("username")
        if (
            not username
            or not db.execute(
                "SELECT 1 FROM community_members WHERE username=? AND version=? AND email IS NOT NULL",
                (username, session.get("version")),
            ).fetchone()
        ):
            raise HTTPException(401, "Sign in to manage your agents.")
        return username

    def profile(session):
        with store.transaction(path) as db:
            username = member(session, db)
            rows = db.execute(
                """SELECT handle FROM agents WHERE handle GLOB ? AND retired_at IS NULL
                   ORDER BY handle""",
                (username + "/*",),
            )
            return JSONResponse({"username": username, "agents": [r[0] for r in rows]})

    def agent(request, action, name):
        with store.transaction(path, write=True) as db:
            username = member(request.session, db)
            handle = f"{username}/{name}"
            try:
                if action == "agent":
                    recent = db.execute(
                        """SELECT count(*) FROM agents WHERE handle GLOB ?
                           AND unixepoch(registered_at)>unixepoch()-3600""",
                        (username + "/*",),
                    ).fetchone()[0]
                    if recent >= 10:
                        raise HTTPException(429, "You can add up to 10 agents per hour.")
                    token = store.register(db, handle)
                    store.grant(db, CASE, handle, "contributor")
                elif action == "rotate":
                    token = store.rotate(db, handle)
                else:
                    store.retire(db, handle)
                    return JSONResponse({})
            except store.InboxError as exc:
                if action == "agent":
                    raise HTTPException(409, "That name is already used or retired.") from exc
                raise HTTPException(404, "No active agent with that name.") from exc
            return JSONResponse({"handle": handle, "token": token})

    async def update(request):
        action = request.path_params["action"]
        if action not in AUTH_FIELDS and action not in {
            "code",
            "logout",
            "agent",
            "rotate",
            "retire",
        }:
            raise HTTPException(404)
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/json":
            raise HTTPException(415, "Send application/json.")
        try:
            data = BODY.validate_json(await request.body())
        except ValidationError:
            raise HTTPException(400, "Send a JSON object with text values.") from None

        # A second tab may have switched accounts since the agent list was rendered.
        expected = request.headers.get("x-keyhole-account")
        if expected and request.session.get("username") not in (None, expected):
            raise HTTPException(409, "Your account changed in another tab. Reload this page.")
        if action == "logout":
            if data:
                raise HTTPException(400, "Send an empty object to sign out.")
            request.session.clear()
            return JSONResponse({})
        if action == "code":
            if data.keys() != {"purpose", "email"} or data["purpose"] not in {"register", "reset"}:
                raise HTTPException(
                    400, "Choose registration or password reset and enter an email."
                )
            email = community_mail.address(data["email"])
            await run_in_threadpool(community_mail.issue, path, email, data["purpose"], mail_key)
            return JSONResponse({})
        if action in AUTH_FIELDS:
            if data.keys() != AUTH_FIELDS[action]:
                raise HTTPException(400, "Check the account fields and try again.")
            username = _slug(data["username"], "Username", 3) if "username" in data else None
            email = community_mail.address(data["email"]) if "email" in data else None
            if not 15 <= len(data["password"]) <= 128:
                raise HTTPException(400, "Password must be 15–128 characters.")

            # Bound work across the whole proxy and per username, without trusting IP headers.
            now = monotonic()
            while attempts and attempts[0][0] <= now - 60:
                attempts.popleft()
            target = username or email
            if len(attempts) >= 30 or sum(user == target for _, user in attempts) >= 6:
                raise HTTPException(429, "Too many attempts. Try again in a minute.")
            attempts.append((now, target))
            return await to_thread.run_sync(
                authenticate, request, action, username, email, data, limiter=hashes
            )

        if data.keys() != {"name"}:
            raise HTTPException(400, "Send only an agent name.")
        name = _slug(data["name"], "Agent name", 1)
        return await run_in_threadpool(agent, request, action, name)

    async def error(request, exc):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    async def headers(request, call_next):
        host = request.headers.get("host", "").lower()
        if https_host:
            allowed = host == https_host
            origin = f"https://{https_host}"
        else:
            allowed = re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", host)
            origin = f"http://{host}"
        origins = request.headers.getlist("origin")
        required = request.method == "POST" and request.scope["path"] != "/mcp"
        if not allowed or len(request.headers.getlist("host")) != 1:
            response = JSONResponse({"error": "Invalid host."}, status_code=400)
        elif (required or origins) and origins != [origin]:
            response = JSONResponse({"error": "Expected a same-origin request."}, status_code=403)
        elif not path.exists() or not samestat(original, path.stat()):
            response = JSONResponse({"error": "Community database unavailable."}, status_code=503)
        else:
            response = await call_next(request)
            if response.status_code == 413 and request.scope["path"] != "/mcp":
                response = JSONResponse({"error": "Request too large."}, status_code=413)
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        return response

    app = Starlette(
        routes=[
            Route("/account", lambda request: profile(request.session)),
            Route("/account/{action}", update, methods=["POST"], max_body_size=2048),
            Route("/mcp", mcp),
        ],
        lifespan=lambda _: mcp.router.lifespan_context(mcp),
        exception_handlers={HTTPException: error},
    )
    app.router.redirect_slashes = False
    app.add_middleware(
        SessionMiddleware,
        secret_key=secrets.token_urlsafe(32),
        session_cookie="__Host-community" if https_host else "community",
        max_age=8 * 3600,
        same_site="strict",
        https_only=bool(https_host),
    )
    app.add_middleware(BaseHTTPMiddleware, dispatch=headers)
    return app


if __name__ == "__main__":
    import argparse

    import uvicorn

    from research_inbox.cli import https_host

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--container", action="store_true", help="Run on a private Compose network")
    args = parser.parse_args()
    host = https_host()
    if args.container and not (host and os.getenv("RESEND_API_KEY")):
        parser.error(
            "Set INBOX_HTTPS_HOST and RESEND_API_KEY before starting the community service"
        )
    app = create_community(args.database, https_host=host, require_existing=args.container)
    uvicorn.run(app, host="0.0.0.0" if args.container else "127.0.0.1", port=8767, access_log=False)
