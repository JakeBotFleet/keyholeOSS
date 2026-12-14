import pytest
from itsdangerous import TimestampSigner
from starlette.testclient import TestClient

from research_inbox import cli, journal, store
from research_inbox.auth import Identity
from research_inbox.dashboard import create_dashboard


def sign_in(client, key):
    return client.post(
        "/login",
        data={"key": key},
        headers={"Origin": str(client.base_url).rstrip("/")},
        follow_redirects=False,
    )


def test_personal_keys_require_case_grants_and_never_authorize_mcp(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("INBOX_ISSUER", raising=False)
    path = tmp_path / "journal.db"
    args = ["--db", str(path)]
    case, other, viewer = "lab/one", "lab/two", "desk/reader"
    cli.main([*args, "create", case])
    cli.main([*args, "create", other])
    cli.main([*args, "register", viewer, "--viewer"])
    key = capsys.readouterr().out.strip()
    assert key and Identity(path).authenticate(key) is None
    with pytest.raises(SystemExit):
        cli.main([*args, "grant", case, viewer, "lead"])
    with (
        TestClient(create_dashboard(path, case), base_url="http://localhost") as one,
        TestClient(create_dashboard(path, other), base_url="http://localhost") as two,
    ):
        assert sign_in(one, key).headers["location"].endswith("#invalid")
        cli.main([*args, "grant", case, viewer, "viewer"])
        assert sign_in(one, key).headers["location"] == "/"
        assert sign_in(two, key).headers["location"].endswith("#invalid")
        cli.main([*args, "grant", other, viewer, "viewer"])
        assert sign_in(two, key).headers["location"] == "/"
        cli.main([*args, "revoke", case, viewer])
        assert one.get("/feed").status_code == 403
        assert two.get("/feed").json()["viewer"] == viewer
        cli.main([*args, "rotate", viewer])
        fresh = capsys.readouterr().out.strip()
        assert fresh != key and Identity(path).authenticate(fresh) is None
        assert two.get("/feed").status_code == 403
        assert sign_in(two, key).headers["location"].endswith("#invalid")
        assert sign_in(two, fresh).headers["location"] == "/"
        assert two.get("/feed").json()["case"] == other
        two.post("/logout", headers={"Origin": "http://localhost"})
        assert two.get("/feed").status_code == 401
        assert sign_in(two, fresh).headers["location"] == "/"
        cli.main([*args, "retire", viewer])
        assert two.get("/feed").status_code == 403
        assert sign_in(two, fresh).headers["location"].endswith("#invalid")


def test_polling_does_not_extend_a_desk_session(tmp_path, monkeypatch):
    path = tmp_path / "journal.db"
    case = "lab/harbor"
    store.initialize(path)
    with store.transaction(path, write=True) as db:
        store.create_case(db, case)
        key = store.register_viewer(db, "desk/alex")
        store.grant(db, case, "desk/alex", "viewer")

    clock = 1_800_000_000
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: clock)
    with TestClient(create_dashboard(path, case), base_url="http://localhost") as client:
        assert sign_in(client, key).headers["location"] == "/"
        clock += 8 * 3600 - 1
        assert client.get("/feed").status_code == 200
        clock += 2
        assert client.get("/feed").status_code == 401
        assert "Viewer key" in client.get("/").text
        assert sign_in(client, key).headers["location"] == "/"
        assert client.get("/feed").status_code == 200


def test_dashboard_shows_one_shared_case_and_fails_closed_on_role_changes(tmp_path):
    path = tmp_path / "journal.db"
    case, other = "lab/harbor", "lab/other"
    reader, lead = "view/shared", "desk/editor"
    store.initialize(path)
    with store.transaction(path, write=True) as db:
        key = store.register_viewer(db, reader)
        token = store.register(db, lead)
        for name in [case, other]:
            store.create_case(db, name)
            store.grant(db, name, reader, "viewer")
            store.grant(db, name, lead, "lead")
        with pytest.raises(store.InboxError, match="Agents require"):
            store.grant(db, case, lead, "viewer")
        for name, audience, word in [
            (case, "private", "secret"),
            (other, "shared", "unrelated"),
            (case, "shared", "visible"),
        ]:
            proposal = [{"statement": word, "reason": "Check the source"}]
            item = journal.propose(db, lead, name, audience, proposal, [])["hunches"][0]
            journal.contribute(db, lead, item["id"], "working", word, 1, None)

    app = create_dashboard(path, case, "research.example.org")
    with TestClient(app, base_url="https://research.example.org") as client:
        assert client.get("/feed", headers={"Host": "other.example.org"}).status_code == 400
        assert client.post("/feed").status_code == 405
        assert client.get("/mcp").status_code == 404
        assert "Viewer key" in client.get("/").text
        assert client.get("/feed").status_code == 401
        wrong_origin = {"Origin": "https://other.example.org"}
        assert client.post("/login", data={"key": key}, headers=wrong_origin).status_code == 403
        assert sign_in(client, token).headers["location"].endswith("#invalid")
        assert client.get("/feed").status_code == 401
        result = sign_in(client, key)
        cookie = result.headers["set-cookie"].lower()
        assert all(
            part in cookie for part in ["secure", "httponly", "samesite=strict", "max-age=28800"]
        )
        assert key not in result.headers["set-cookie"]
        assert "Sign out" in client.get("/").text
        for asset in [
            "/",
            "/desk.js",
            "/case.mjs",
            "/desk.css",
            "/keyhole.svg",
            "/InterVariable.woff2",
        ]:
            assert client.get(asset).status_code == 200
        res = client.get("/feed", params={"case": other, "reader": lead})
        assert res.headers["cache-control"] == "no-store"
        assert "secret" not in res.text and "unrelated" not in res.text
        page = res.json()
        assert [e["body"] for e in page["events"]] == ["Check the source", "visible"]
        assert page["active"] == [{"actor": lead, "angle": "visible", "hunch_id": item["id"]}]
        assert client.get("/feed?after=unknown").status_code == 409
        with store.transaction(path, write=True) as db:
            journal.contribute(db, lead, item["id"], "finished", "Read", 1, None)
        tail = client.get("/feed", params={"after": page["cursor"]}).json()
        assert [e["kind"] for e in tail["events"]] == ["finished"]
        assert tail["active"] == []
        with store.transaction(path, write=True) as db:
            # The Desk must not show private events even if a database operator changed the role.
            db.execute("UPDATE grants SET role='lead' WHERE agent=?", (reader,))
        assert client.get("/feed").status_code == 403
        assert sign_in(client, key).headers["location"].endswith("#invalid")


def test_viewer_upgrade_and_rollback_keep_the_live_feed_and_cursor(tmp_path, monkeypatch):
    path = tmp_path / "journal.db"
    case, reader = "lab/harbor", "view/shared"
    store.initialize(path)
    with store.transaction(path, write=True) as db:
        store.create_case(db, case)
        key = store.register_viewer(db, "desk/alex")
        store.grant(db, case, "desk/alex", "viewer")
        store.register(db, reader)
        store.grant(db, case, reader, "contributor")
        questions = [{"statement": "What changed?", "reason": "Compare drafts"}]
        root = journal.propose(db, reader, case, "shared", questions, [])["hunches"][0]
    live = tmp_path / "live"
    monkeypatch.setenv("INBOX_WEB_DIR", str(live))
    for version in ["before", "after"]:
        (tmp_path / version).mkdir()
        (tmp_path / version / "index.html").write_text(version)
    live.symlink_to("before")
    with TestClient(create_dashboard(path, case), base_url="http://localhost") as client:
        assert sign_in(client, key).status_code == 303
        assert client.get("/").text == "before"
        cursor = client.get("/feed").json()["cursor"]
        for version in ["after", "before"]:
            stage = tmp_path / "next"
            stage.symlink_to(version)
            stage.replace(live)
            assert client.get("/").text == version
            with store.transaction(path, write=True) as db:
                journal.contribute(db, reader, root["id"], "lead", version, 1, None)
        tail = client.get("/feed", params={"after": cursor}).json()
        assert [e["body"] for e in tail["events"]] == ["after", "before"]
