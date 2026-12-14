"""Take a consistent online snapshot, including committed changes in the WAL."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


def check_snapshot(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("Backup integrity check failed")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("Backup contains broken references")
    # Compare tables, triggers and visibility views without running DDL on the journal.
    schema = Path(__file__).resolve().parents[1] / "research_inbox/schema.sql"
    objects = "SELECT name, sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' ORDER BY name"
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript(schema.read_text())
        if db.execute(objects).fetchall() != expected.execute(objects).fetchall():
            raise RuntimeError("Journal schema differs from this release. Check migrations.")
    if not db.execute("SELECT 1 FROM investigations LIMIT 1").fetchone():
        raise RuntimeError("Journal contains no investigations")


def backup(directory):
    folder = directory / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    dest = folder / f"journal-{stamp}.db"
    with NamedTemporaryFile(dir=folder, delete_on_close=False) as temp:
        with (
            closing(
                sqlite3.connect((directory / "journal.db").as_uri() + "?mode=ro", uri=True)
            ) as src,
            closing(sqlite3.connect(temp.name)) as out,
        ):
            src.backup(out)
            check_snapshot(out)
        Path(temp.name).replace(dest)
    for expired in sorted(folder.glob("journal-*.db"))[:-48]:
        expired.unlink()
    return dest


if __name__ == "__main__":
    print(backup(Path.cwd()))
