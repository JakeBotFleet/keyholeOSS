from pathlib import Path
from urllib.parse import urlsplit

import jwt
from starlette.authentication import (
    AuthCredentials,
    AuthenticationBackend,
    AuthenticationError,
    SimpleUser,
)
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from .store import InboxError, digest, transaction


class Identity:
    """One credential mode per process. Only local grants convey privileges."""

    def __init__(self, path: Path, issuer: str | None = None):
        self.path = path
        self.issuer = issuer
        if issuer is not None:
            url = urlsplit(issuer)
            local = url.hostname in {"localhost", "127.0.0.1", "::1"}
            if (
                not url.hostname
                or url.username is not None
                or url.query
                or url.fragment
                or issuer.endswith("/")
                or not (url.scheme == "https" or (local and url.scheme == "http"))
            ):
                raise InboxError(
                    "INBOX_ISSUER must be the HTTPS realm URL without a trailing slash"
                )
            self.keys = jwt.PyJWKClient(issuer + "/protocol/openid-connect/certs", timeout=5)

    def authenticate(self, token: str) -> str | None:
        if not token or not token.isascii():
            return None
        if self.issuer is not None:
            try:
                key = self.keys.get_signing_key_from_jwt(token)
                claims = jwt.decode(
                    token,
                    key.key,
                    algorithms=["RS256"],
                    audience="research-inbox",
                    issuer=self.issuer,
                    options={"require": ["exp", "sub", "typ"]},
                )
            except (jwt.PyJWTError, ValueError, TypeError):
                return None
            if claims["typ"] != "Bearer":
                return None
            where, params = "issuer=? AND subject=?", (self.issuer, claims["sub"])
        else:
            where, params = "token_hash=?", (digest(token),)
        with transaction(self.path) as db:
            row = db.execute(
                f"SELECT handle FROM agents WHERE retired_at IS NULL AND {where}", params
            ).fetchone()
            return row[0] if row else None


class AgentAuth(AuthenticationBackend):
    def __init__(self, identity: Identity):
        self.identity = identity

    async def authenticate(self, conn):
        headers = conn.headers.getlist("authorization")
        scheme, _, token = headers[0].partition(" ") if len(headers) == 1 else ("", "", "")
        if scheme.lower() == "bearer":
            actor = await run_in_threadpool(self.identity.authenticate, token)
            if actor:
                return AuthCredentials(["authenticated"]), SimpleUser(actor)
        raise AuthenticationError()

    @staticmethod
    def unauthorized(conn, exc):
        return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
