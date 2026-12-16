"""Initialize, back up or recover a dedicated Keyhole community database."""

import argparse
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from deploy import backup
from research_inbox import store

CASE = "community/trace"
APPLICATION_ID = b"KHCM"

# Replay the same migrations for the reference schema and the live database.
MEMBERS = """CREATE TABLE community_members (
    username TEXT PRIMARY KEY, password_hash TEXT NOT NULL
) STRICT"""
VERIFICATION = (
    "ALTER TABLE community_members ADD COLUMN email TEXT",
    "ALTER TABLE community_members ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
    "CREATE UNIQUE INDEX member_email ON community_members(email)",
    """CREATE TABLE community_mail (
        id INTEGER PRIMARY KEY, recipient BLOB NOT NULL, purpose TEXT NOT NULL,
        sent_at INTEGER NOT NULL, proof BLOB, remaining INTEGER NOT NULL DEFAULT 5
    ) STRICT""",
)
EVENT_INDEX = "CREATE INDEX community_event_time ON events(at)"


def has_email(db):
    return any(r[1] == "email" for r in db.execute("PRAGMA table_info(community_members)"))


def check(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 1):
        raise RuntimeError("Unknown community database version")
    # Both previews predate versioning. Verify the old schema as-is before upgrading.
    schema = (MEMBERS,)
    if version == 1 or has_email(db):
        schema += VERIFICATION
    if version == 1:
        schema += (EVENT_INDEX,)
    backup.check_snapshot(db, extra_schema=schema, application_id=int.from_bytes(APPLICATION_ID))
    if db.execute("SELECT name FROM investigations LIMIT 2").fetchall() != [(CASE,)]:
        raise RuntimeError(f"The community database must contain only {CASE}")


def empty_destination(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists(follow_symlinks=False):
        raise FileExistsError("Use a new path without an existing database")


def initialize(path):
    empty_destination(path)
    with TemporaryDirectory(dir=path.parent) as directory:
        new = Path(directory) / "community.db"
        store.initialize(new)
        with store.transaction(new, write=True) as db:
            db.execute(f"PRAGMA application_id = {int.from_bytes(APPLICATION_ID)}")
            db.execute(MEMBERS)
            store.create_case(db, CASE)
        prepare(new)
        backup.publish(new, path)


def prepare(path):
    # Check the marker before SQLite can create sidecars beside a private journal.
    with path.open("rb") as file:
        file.seek(68)
        if file.read(4) != APPLICATION_ID:
            raise store.InboxError("Use a dedicated community database, not an existing journal")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            check(db)
            if not has_email(db):
                for statement in VERIFICATION:
                    db.execute(statement)
            db.execute(EVENT_INDEX)
            db.execute("PRAGMA user_version = 1")
        check(db)


def upload(snapshot):
    restic = ["restic", "--no-cache"]
    # Use one retention group across one-shot containers with different hostnames.
    group = ["--host", "keyhole-community", "--tag", "keyhole-community"]
    with snapshot.open("rb") as source:
        subprocess.run(
            [*restic, "backup", "--stdin", "--stdin-filename", "community.db", *group],
            stdin=source,
            check=True,
        )
    subprocess.run(
        [*restic, "forget", *group, "--path", "/community.db", "--keep-last", "7", "--prune"],
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("init", "backup", "restore"):
        command = commands.add_parser(action)
        command.add_argument("directory", type=Path)
        if action == "backup":
            command.add_argument("--upload", action="store_true", help="Archive with restic")
        if action == "restore":
            command.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    path = args.directory.absolute() / "community.db"
    if args.action == "init":
        initialize(path)
    elif args.action == "backup":
        snapshot = backup.backup(
            path.parent,
            name="community",
            check=check,
            keep=7,
            upload=upload if args.upload else None,
        )
        print(snapshot)
    else:
        empty_destination(path)
        backup.verified_copy(args.snapshot, path, check)
