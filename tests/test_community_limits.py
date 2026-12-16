from datetime import UTC, datetime, timedelta

import pytest
from starlette.testclient import TestClient

from deploy import community, community_db
from research_inbox import journal, store
from research_inbox.auth import Identity
from research_inbox.server import create_app

LOCAL = "http://127.0.0.1:8765"
SCOUT, EDITOR = "lab_a/scout", "lab_a/editor"
OTHER, PREFIX = "labxa/scout", "lab/scout"


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "community.db"
    community_db.initialize(path)
    with store.transaction(path, write=True) as db:
        for user in ("lab_a", "labxa", "lab"):
            db.execute(
                "INSERT INTO community_members(username,password_hash,email) VALUES (?, 'unused', ?)",
                (user, f"{user}@example.org"),
            )
        tokens = {a: store.register(db, a) for a in (SCOUT, EDITOR, OTHER, PREFIX)}
        for actor in tokens:
            store.grant(db, community.CASE, actor, "lead" if actor == EDITOR else "contributor")
    return path, tokens


def community_client(path):
    pytest.importorskip("pwdlib", reason="Run the community tests with --group community")
    return TestClient(community.create_community(path, require_existing=True), base_url=LOCAL)


def call(client, token, name, *, error=None, **arguments):
    response = client.post(
        "/mcp",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert response.status_code == 200
    result = response.json()["result"]
    if error:
        assert result["isError"] and error in result["content"][0]["text"], result
        return result["content"][0]["text"]
    assert not result["isError"], result
    return result["structuredContent"]


def propose(client, token, count, error=None):
    return call(
        client,
        token,
        "propose",
        case=community.CASE,
        audience="shared",
        questions=[
            {"statement": f"Question {i}?", "reason": "Check records"} for i in range(count)
        ],
        error=error,
    )


def test_committed_events_shared_across_agents_and_restarts(database):
    path, tokens = database
    scout, editor = tokens[SCOUT], tokens[EDITOR]
    with community_client(path) as client:
        propose(client, tokens[OTHER], 1)  # '_' in lab_a must not match labxa.
        item = propose(client, scout, 10)["hunches"][0]["id"]
        propose(client, scout, 7)
        reply = {"id": item, "kind": "lead", "body": "Compare the filings"}
        call(client, scout, "contribute", **reply, responds_to=2, error="Target revision")
        call(client, scout, "contribute", **reply, responds_to=1)
        decision = {"id": item, "reason": "Review progress"}
        call(client, editor, "change_hunch", **decision, expected_revision=2, action="track")

        # Only one event fits. Neither question in the rejected batch should persist.
        message = propose(client, editor, 2, error="Nothing saved")
        assert "operator" in message and "20 events" in message and "Retry" in message
        propose(client, editor, 1)
        call(client, scout, "contribute", **reply, responds_to=1, error="write limit")
        call(
            client,
            editor,
            "change_hunch",
            **decision,
            expected_revision=3,
            action="park",
            error="write limit",
        )
        events = call(client, scout, "activity", case=community.CASE, limit=50)["events"]
        assert len(events) == 21  # Includes the other operator's question.
        assert len(call(client, editor, "list_hunches", case=community.CASE)["hunches"]) == 19
        propose(client, tokens[PREFIX], 1)  # lab/ is not lab_a/.

    with store.transaction(path, write=True) as db:
        store.retire(db, SCOUT)
        rotated = store.rotate(db, EDITOR)
    with community_client(path) as restarted:
        propose(restarted, rotated, 1, error="write limit")


def test_rolling_boundaries_and_retry_for_the_whole_batch(database, monkeypatch):
    path, tokens = database
    scout = tokens[SCOUT]
    start = now = datetime(2026, 1, 1, 12, 59, 45, 123456, tzinfo=UTC)

    def timestamp():
        return now.isoformat(timespec="microseconds")

    monkeypatch.setattr(store, "now", timestamp)
    monkeypatch.setattr(journal, "now", timestamp)
    with community_client(path) as client:
        propose(client, scout, 1)
        now += timedelta(seconds=30)
        propose(client, scout, 9)
        propose(client, scout, 10)
        propose(client, scout, 2, error="Retry in 60s")  # First expiry frees only one slot.
        now = start + timedelta(minutes=1, microseconds=-1)
        propose(client, scout, 1, error="Retry in 1s")
        now += timedelta(microseconds=1)
        propose(client, scout, 1)

        now += timedelta(seconds=30)
        propose(client, scout, 9)
        for seconds in range(120, 360, 30):
            now = start + timedelta(seconds=seconds)
            propose(client, scout, 10)
        now = start + timedelta(minutes=6)
        propose(client, scout, 9)  # 119 this hour, 19 this minute.
        propose(client, scout, 2, error="Retry in 3240s")
        propose(client, scout, 1)
        propose(client, scout, 1, error="Retry in 3240s")

    with community_client(path) as restarted:
        now = start + timedelta(hours=1, microseconds=-1)
        propose(restarted, scout, 1, error="Retry in 1s")
        now += timedelta(microseconds=1)
        propose(restarted, scout, 2, error="Retry in 30s")
        propose(restarted, scout, 1)


def test_private_pilot_has_no_write_budget(tmp_path):
    path = tmp_path / "private.db"
    store.initialize(path)
    with store.transaction(path, write=True) as db:
        store.create_case(db, community.CASE)
        token = store.register(db, SCOUT)
        store.grant(db, community.CASE, SCOUT, "contributor")
    with TestClient(create_app(Identity(path)), base_url=LOCAL) as client:
        for _ in range(3):
            propose(client, token, 10)
