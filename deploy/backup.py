"""Take a consistent online snapshot, including committed changes in the WAL."""

import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


def _schema(db):
    objects = "SELECT name, sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' ORDER BY name"
    for name, sql in db.execute(objects):
        # The two preview table definitions shipped with different indentation.
        # Neither contains literals. Keep triggers, views and pilot DDL byte-exact.
        if name in ("community_members", "community_mail"):
            sql = re.sub(r"\s*([(),])\s*", r"\1", sql)
        yield name, sql


def check_snapshot(db, *, extra_schema=(), application_id=0):
    if db.execute("PRAGMA application_id").fetchone()[0] != application_id:
        raise RuntimeError("Wrong database type for this backup")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("Backup integrity check failed")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("Backup contains broken references")
    # Compare tables, triggers and visibility views without running DDL on the journal.
    schema = Path(__file__).resolve().parents[1] / "research_inbox/schema.sql"
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript(schema.read_text())
        for statement in extra_schema:
            expected.execute(statement)
        if list(_schema(db)) != list(_schema(expected)):
            raise RuntimeError("Journal schema differs from this release. Check migrations.")
    if not db.execute("SELECT 1 FROM investigations LIMIT 1").fetchone():
        raise RuntimeError("Journal contains no investigations")


def publish(source, dest):
    for suffix in ("-wal", "-shm", "-journal"):
        if dest.with_name(dest.name + suffix).exists(follow_symlinks=False):
            raise FileExistsError("Use a new path without SQLite sidecars")
    dest.hardlink_to(source)


def verified_copy(source, dest, check):
    # The final path must never expose a partial copy or overwrite a live database.
    with NamedTemporaryFile(dir=dest.parent, delete_on_close=False) as temp:
        with (
            closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(temp.name)) as out,
        ):
            src.backup(out)
            check(out)
        publish(temp.name, dest)


def backup(directory, *, name="journal", check=check_snapshot, keep=48, upload=None):
    from fcntl import LOCK_EX, flock

    # A scheduled run and a pre-upgrade run share the same local and remote retention.
    with (directory / ".backup.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        folder = directory / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        dest = folder / f"{name}-{stamp}.db"
        verified_copy(directory / f"{name}.db", dest, check)
        # Rotate only generated snapshots, never a separately named pre-upgrade copy.
        previous = (
            path
            for path in folder.glob(f"{name}-*.db")
            if path != dest and re.fullmatch(r"\d{8}T\d{12}Z", path.stem.removeprefix(f"{name}-"))
        )
        for expired in sorted(previous, reverse=True)[keep - 1 :]:
            expired.unlink(missing_ok=True)
        if upload:
            upload(dest)
        return dest


if __name__ == "__main__":
    print(backup(Path.cwd()))
