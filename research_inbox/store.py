import hashlib
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

# Desk keys have their own identity namespace. Never populate the MCP token_hash,
# even on a journal that may be opened by an older release.
DESK_ISSUER = "urn:research-inbox:desk"


class InboxError(ValueError):
    """A rejected operation with a message suitable for its caller."""


def now():
    return datetime.now(UTC).isoformat(timespec="microseconds")


@contextmanager
def transaction(path: Path, *, write: bool = False):
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode={mode}", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        # Acquire the writer slot before reading the revision we will extend.
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        with db:
            yield db


def initialize(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists():
        return
    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(Path(__file__).with_name("schema.sql").read_text())


def _name(value: str):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}/[a-z0-9][a-z0-9_-]{0,47}", value):
        raise InboxError("Use two lowercase slugs separated by /, e.g. lab/harbor or sam/scout")
    return value


def create_case(db, case: str):
    if not db.execute("INSERT OR IGNORE INTO investigations VALUES (?)", (_name(case),)).rowcount:
        raise InboxError("Investigation already exists")


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def register(
    db, agent: str, *, issuer: str | None = None, subject: str | None = None
) -> str | None:
    if issuer is not None and not (subject and subject.strip() == subject):
        raise InboxError("Supply the Keycloak service account's subject with --subject")
    if issuer is None and subject is not None:
        raise InboxError("Set INBOX_ISSUER to register a Keycloak identity")
    token = secrets.token_urlsafe(32) if issuer is None else None
    inserted = db.execute(
        """INSERT OR IGNORE INTO agents(handle, token_hash, issuer, subject, registered_at)
           VALUES (?,?,?,?,?)""",
        (_name(agent), digest(token) if token else None, issuer, subject, now()),
    )
    if not inserted.rowcount:
        raise InboxError("Handle or issuer/subject already used")
    return token


def register_viewer(db, handle: str) -> str:
    key = secrets.token_urlsafe(32)
    register(db, handle, issuer=DESK_ISSUER, subject=digest(key).hex())
    return key


def rotate(db, agent: str) -> str:
    token = secrets.token_urlsafe(32)
    if db.execute(
        "UPDATE agents SET subject=? WHERE handle=? AND issuer=? AND retired_at IS NULL",
        (digest(token).hex(), agent, DESK_ISSUER),
    ).rowcount:
        return token
    changed = db.execute(
        "UPDATE agents SET token_hash=? WHERE handle=? AND token_hash IS NOT NULL",
        (digest(token), agent),
    )
    if not changed.rowcount:
        raise InboxError("No active local credential for that handle")
    return token


def grant(db, case: str, agent: str, role: str):
    if not db.execute("SELECT 1 FROM investigations WHERE name = ?", (case,)).fetchone():
        raise InboxError("Unknown investigation")
    account = db.execute(
        "SELECT issuer FROM agents WHERE handle = ? AND retired_at IS NULL", (agent,)
    ).fetchone()
    if not account:
        raise InboxError("Unknown or retired handle")
    if (role == "viewer") != (account["issuer"] == DESK_ISSUER):
        raise InboxError("Desk accounts require viewer access. Agents require contributor or lead.")
    # Viewers use the existing shared-only visibility rules, with no MCP credential.
    if role == "viewer":
        role = "contributor"
    db.execute(
        """INSERT INTO grants VALUES (?,?,?)
           ON CONFLICT (agent, investigation) DO UPDATE SET role = excluded.role""",
        (agent, case, role),
    )


def revoke(db, case: str, agent: str):
    if not db.execute(
        "DELETE FROM grants WHERE agent = ? AND investigation = ?", (agent, case)
    ).rowcount:
        raise InboxError("Grant not found")


def retire(db, agent: str):
    if not db.execute(
        "UPDATE agents SET retired_at = ?, token_hash = NULL WHERE handle = ? AND retired_at IS NULL",
        (now(), agent),
    ).rowcount:
        raise InboxError("Unknown or retired handle")
    db.execute("DELETE FROM grants WHERE agent = ?", (agent,))
