import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from research_inbox import journal, store
from research_inbox.auth import Identity

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "backup.py"


def test_backup_includes_committed_wal_and_stays_independent(tmp_path):
    path = tmp_path / "journal.db"
    store.initialize(path)
    with closing(sqlite3.connect(path)) as writer:
        store.create_case(writer, "lab/harbor")
        writer.commit()
        store.create_case(writer, "lab/pending")
        subprocess.run([sys.executable, SCRIPT], cwd=tmp_path, check=True, timeout=10)
        writer.commit()
    (snapshot,) = (tmp_path / "backups").glob("*.db")
    assert snapshot.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(snapshot)) as restored:
        assert restored.execute("SELECT name FROM investigations").fetchall() == [("lab/harbor",)]


def test_recovered_agents_resume_at_the_same_cursor_without_exposing_private_work(tmp_path):
    path = tmp_path / "journal.db"
    case, lead, scout = "lab/harbor", "desk/editor", "east/scout"
    store.initialize(path)
    with store.transaction(path, write=True) as db:
        store.create_case(db, case)
        editor = store.register(db, lead)
        token = store.register(db, scout)
        store.grant(db, case, lead, "lead")
        store.grant(db, case, scout, "contributor")
        questions = [{"statement": "Who drafted it?", "reason": "Check the public record"}]
        root = journal.propose(db, lead, case, "shared", questions, [])["hunches"][0]
        journal.propose(db, lead, case, "private", questions, [])
        work = journal.contribute(db, scout, root["id"], "working", "Check hearings", 1, None)
    subprocess.run([sys.executable, SCRIPT], cwd=tmp_path, check=True, timeout=10)
    (snapshot,) = (tmp_path / "backups").glob("*.db")
    assert Identity(snapshot).authenticate(editor) == lead
    assert Identity(snapshot).authenticate(token) == scout
    with store.transaction(snapshot, write=True) as db:
        assert len(journal.activity(db, lead, case, None, 50)["events"]) == 3
        page = journal.activity(db, scout, case, root["event_id"], 50)
        assert [e["id"] for e in page["events"]] == [work["event_id"]]
        assert journal.read(db, scout, root["id"], 0, 50)["hunch"]["working"][0]["agent"] == scout
        next_event = journal.contribute(db, scout, root["id"], "lead", "Next hearing", 2, None)
        assert next_event["revision"] == 3
    with store.transaction(path) as db:
        assert journal.activity(db, scout, case, work["event_id"], 50)["events"] == []


@pytest.mark.parametrize("damage", ["DROP TRIGGER no_event_delete", "DELETE FROM investigations"])
def test_backup_rejects_structurally_valid_but_incompatible_journals(tmp_path, damage):
    path = tmp_path / "journal.db"
    store.initialize(path)
    with closing(sqlite3.connect(path)) as db:
        store.create_case(db, "lab/harbor")
        db.commit()
        subprocess.run([sys.executable, SCRIPT], cwd=tmp_path, check=True, timeout=10)
        (good,) = (tmp_path / "backups").glob("*.db")
        db.execute(damage)
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    attempt = subprocess.run([sys.executable, SCRIPT], check=False, cwd=tmp_path, timeout=10)
    assert attempt.returncode != 0
    assert list((tmp_path / "backups").iterdir()) == [good]


def test_ordinary_writes_never_recreate_a_missing_journal(tmp_path):
    path = tmp_path / "journal.db"
    with pytest.raises(sqlite3.OperationalError), store.transaction(path, write=True):
        pass
    assert not path.exists()
