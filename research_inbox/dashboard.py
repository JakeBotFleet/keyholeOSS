"""Single-case, read-only workspace with personal Desk sign-in."""

import os
import secrets
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import journal, store


def create_dashboard(path: Path, case: str, https_host: str | None = None):
    def viewer(db, subject):
        # Check the current grant in the same snapshot as the research, never in the cookie.
        row = db.execute(
            """SELECT a.handle FROM agents a JOIN grants g ON g.agent=a.handle
               WHERE a.issuer=? AND a.subject=? AND a.retired_at IS NULL
               AND g.investigation=? AND g.role='contributor'""",
            (store.DESK_ISSUER, subject, case),
        ).fetchone()
        return row[0] if row else None

    def sign_in(subject):
        with store.transaction(path) as db:
            return viewer(db, subject)

    async def home(request):
        page = "index.html" if request.session.get("viewer") else "login.html"
        return await files.get_response(page, request.scope)

    async def login(request):
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/x-www-form-urlencoded":
            return Response(status_code=415)
        key = (await request.form()).get("key", "").strip()
        subject = store.digest(key).hex()
        if not await run_in_threadpool(sign_in, subject):
            request.session.clear()
            return RedirectResponse("/login.html#invalid", status_code=303)
        request.session["viewer"] = subject
        return RedirectResponse("/", status_code=303)

    def logout(request):
        request.session.clear()
        return RedirectResponse("/login.html", status_code=303)

    def feed(request):
        if not (subject := request.session.get("viewer")):
            return Response(status_code=401)
        with store.transaction(path) as db:
            db.execute("PRAGMA query_only = ON")
            reader = viewer(db, subject)
            if not reader:
                request.session.clear()
                return Response(status_code=403)
            try:
                page = journal.activity(db, reader, case, request.query_params.get("after"), 50)
            except store.InboxError:
                # Cursor from an older snapshot, e.g. after restoring a backup.
                return Response(status_code=409)
            active = db.execute(
                """SELECT a.hunch_id, a.actor, a.angle FROM active_work a
                   JOIN visible_hunches h ON h.id=a.hunch_id
                   WHERE h.reader=? AND h.investigation=? ORDER BY a.hunch_id, a.actor""",
                (reader, case),
            )
            return JSONResponse(
                {**page, "case": case, "viewer": reader, "active": [dict(row) for row in active]}
            )

    web = os.environ.get("INBOX_WEB_DIR", Path(__file__).with_name("web"))
    files = StaticFiles(directory=web, html=True)
    app = Starlette(
        routes=[
            Route("/", home),
            Route("/login", login, methods=["POST"]),
            Route("/logout", logout, methods=["POST"]),
            Route("/feed", feed),
            Mount("/", app=files),
        ]
    )
    # A restart signs everyone out. No persistent signing key to distribute or back up.
    app.add_middleware(
        SessionMiddleware,
        secret_key=secrets.token_urlsafe(32),
        session_cookie="__Host-desk" if https_host else "desk",
        max_age=8 * 3600,
        same_site="strict",
        https_only=bool(https_host),
    )
    app.add_middleware(RequestBodyLimitMiddleware, max_body_size=1024)
    hosts = ["localhost", "127.0.0.1"]
    if https_host:
        hosts.append(https_host)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts, www_redirect=False)

    async def headers(request, call_next):
        if request.method == "POST" and request.url.path in ("/login", "/logout"):
            origin = f"https://{https_host}" if https_host else f"http://{request.url.netloc}"
            if request.headers.get("origin") != origin:
                return Response(status_code=403)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; base-uri 'none'; object-src 'none'; form-action 'self'; frame-ancestors 'none'",
                "Referrer-Policy": "same-origin",
                "X-Content-Type-Options": "nosniff",
            }
        )
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=headers)
    return app
