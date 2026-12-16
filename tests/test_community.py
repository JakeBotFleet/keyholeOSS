import re
import secrets
import subprocess
import sys

import httpx
import pytest
from starlette.testclient import TestClient

from deploy import backup, community, community_db, community_mail
from research_inbox import store
from research_inbox.auth import Identity

pytest.importorskip("pwdlib", reason="Run the preview tests with --group community")

LOCAL = "http://127.0.0.1:8765"


def credentials():
    return {"username": secrets.token_hex(6), "password": secrets.token_urlsafe(24)}


@pytest.fixture
def mailbox(monkeypatch):
    messages = []
    key = secrets.token_urlsafe()
    monkeypatch.setenv("RESEND_API_KEY", key)
    monkeypatch.setenv("KEYHOLE_FROM_EMAIL", "accounts@mail.example.org")

    def deliver(url, *, headers, json, timeout):
        assert url == "https://api.resend.com/emails" and timeout < 15
        assert headers["Authorization"] == f"Bearer {key}"
        assert json["from"] == "Keyhole <accounts@mail.example.org>"
        messages.append(json)
        return httpx.Response(
            200, json={"id": secrets.token_hex()}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx, "post", deliver)
    return messages


def proof(client, mailbox, email="reader@example.org", purpose="register"):
    response = client.post("/account/code", json={"email": email, "purpose": purpose})
    assert response.json() == {} and response.headers["cache-control"] == "no-store"
    message = mailbox[-1]
    assert message["to"] == [email.strip().lower()]
    (code,) = re.findall(r"(?m)^[0-9]{8}$", message["text"])
    return {"email": email, "code": code}


def call(client, token, name, **arguments):
    return client.post(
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


def cases(client, token):
    return call(client, token, "list_cases")


def rejected(response, status):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.json().keys() == {"error"} and response.json()["error"]


def test_community_snapshot_recovers_accounts_and_agent_history(tmp_path, mailbox):
    directory = tmp_path / "live"
    recover = tmp_path / "recovered"
    tool = [sys.executable, "-m", "deploy.community_db"]
    subprocess.run([*tool, "init", directory], check=True)
    user = credentials()
    with TestClient(
        community.create_community(directory / "community.db"), base_url=LOCAL
    ) as client:
        client.headers["origin"] = LOCAL
        client.post("/account/register", json=user | proof(client, mailbox)).raise_for_status()
        token = client.post("/account/agent", json={"name": "reader"}).json()["token"]
        profile = client.get("/account").json()
        proposal = call(
            client,
            token,
            "propose",
            case=community.CASE,
            audience="shared",
            questions=[{"statement": "Who spoke?", "reason": "Read the minutes"}],
        ).json()["result"]["structuredContent"]["hunches"][0]
        subprocess.run([*tool, "backup", directory], check=True)
        (snapshot,) = (directory / "backups").glob("community-*.db")
        assert snapshot.stat().st_mode & 0o077 == 0
        assert (
            call(
                client,
                token,
                "contribute",
                id=proposal["id"],
                responds_to=1,
                kind="lead",
                body="After backup",
            ).json()["result"]["structuredContent"]["revision"]
            == 2
        )
    for occupied in (directory, tmp_path / "orphan"):
        if not occupied.exists():
            occupied.mkdir()
            (occupied / "community.db-wal").touch()
        assert subprocess.run([*tool, "restore", occupied, snapshot], check=False).returncode != 0
    subprocess.run([*tool, "restore", recover, snapshot], check=True)
    assert (recover / "community.db").stat().st_mode & 0o077 == 0
    with TestClient(community.create_community(recover / "community.db"), base_url=LOCAL) as client:
        client.headers["origin"] = LOCAL
        assert client.post("/account/login", json=user).json() == profile
        page = call(client, token, "activity", case=community.CASE).json()["result"][
            "structuredContent"
        ]
        assert [e["id"] for e in page["events"]] == [proposal["event_id"]]
        result = call(
            client,
            token,
            "contribute",
            id=proposal["id"],
            responds_to=1,
            kind="lead",
            body="Recovered",
        ).json()["result"]["structuredContent"]
        assert result["revision"] == 2
        rejected(
            client.post(
                "/account/code", json={"email": "reader@example.org", "purpose": "register"}
            ),
            429,
        )
    with store.transaction(directory / "community.db") as db:
        assert (
            db.execute("SELECT body FROM events WHERE revision=2").fetchone()[0] == "After backup"
        )


def test_missing_production_database_never_starts_empty(tmp_path):
    path = tmp_path / "community.db"
    with pytest.raises(FileNotFoundError):
        community.create_community(path, require_existing=True)
    assert not path.exists()


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_initialization_respects_literal_database_names(tmp_path, suffix):
    path = tmp_path / "notes[1].db"
    occupied = tmp_path / (path.name + suffix)
    occupied.symlink_to(tmp_path / "missing")
    with pytest.raises(FileExistsError):
        community.create_community(path)
    assert occupied.is_symlink() and not path.exists()
    occupied.unlink()
    (tmp_path / "notes1.db-wal").touch()
    community.create_community(path)
    assert path.is_file()


def test_community_rotation_keeps_seven_verified_copies_and_leaves_other_files_alone(tmp_path):
    community_db.initialize(tmp_path / "community.db")
    folder = tmp_path / "backups"
    folder.mkdir()
    manual = folder / "community-before-upgrade.db"
    pilot = folder / "journal-20250101T000000000000Z.db"
    manual.touch()
    pilot.touch()
    command = [sys.executable, "-m", "deploy.community_db", "backup", tmp_path]
    copies = [subprocess.check_output(command, text=True).strip() for _ in range(8)]
    assert len(set(copies)) == 8
    assert {str(p) for p in folder.iterdir()} == {str(manual), str(pilot), *copies[-7:]}


@pytest.mark.parametrize(
    "damage",
    [
        "PRAGMA application_id=0",
        "PRAGMA user_version=99",
        "DROP TRIGGER no_event_delete",
        "DROP INDEX member_email",
        "DROP INDEX community_event_time",
        "INSERT INTO investigations VALUES ('another/case')",
    ],
)
def test_incompatible_database_cannot_start_replace_or_displace_backups(tmp_path, damage):
    path = tmp_path / "community.db"
    community_db.initialize(path)
    good = backup.backup(tmp_path, name="community", check=community_db.check)
    before = good.read_bytes()
    with store.transaction(path, write=True) as db:
        db.execute(damage)
    with pytest.raises((store.InboxError, RuntimeError)):
        community.create_community(path, require_existing=True)
    with pytest.raises(RuntimeError):
        backup.backup(tmp_path, name="community", check=community_db.check)
    destination = tmp_path / "recovered.db"
    with pytest.raises(RuntimeError):
        backup.verified_copy(path, destination, community_db.check)
    assert not destination.exists()
    assert list(good.parent.iterdir()) == [good] and good.read_bytes() == before


def test_operator_namespaces_and_credential_lifecycle(tmp_path, mailbox):
    path = tmp_path / "preview" / "community.db"
    first, second = credentials(), credentials()
    # An underscore is literal, not a SQL LIKE wildcard matching the other member.
    first["username"] += "_a"
    second["username"] = first["username"].replace("_", "x")
    name = {"name": "A-" + secrets.token_hex(3)}
    username = first["username"]
    handle = username + "/" + name["name"].lower()
    profile = {"username": username, "agents": [handle]}
    access = {
        "agent": handle,
        "cases": [{"investigation": "community/trace", "role": "contributor"}],
    }
    with TestClient(community.create_community(path), base_url=LOCAL) as client:
        client.headers["origin"] = LOCAL
        rejected(client.get("/account"), 401)
        for action in ("agent", "rotate", "retire"):
            rejected(client.post(f"/account/{action}", json=name), 401)
        signup = client.post(
            "/account/register",
            json=dict(first, username=username.upper(), **proof(client, mailbox)),
        )
        assert signup.json() == {"username": username, "agents": []}
        cookie = signup.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "secure" not in cookie
        other_proof = proof(client, mailbox, "second@example.org")
        rejected(client.post("/account/register", json=first | other_proof), 409)
        assert client.post("/mcp").status_code == 401
        issued = client.post("/account/agent", json=name)
        assert issued.headers["cache-control"] == "no-store"
        assert issued.json().keys() == {"handle", "token"} and issued.json()["handle"] == handle
        token = issued.json()["token"]
        assert client.get("/account").json() == profile
        assert client.post("/account/logout", json={}).json() == {}
        rejected(client.get("/account"), 401)
        assert cases(client, token).json()["result"]["structuredContent"] == access

        assert client.post("/account/register", json=second | other_proof).json()["agents"] == []
        rejected(client.post("/account/rotate", json=name), 404)
        for action in ("agent", "rotate", "retire"):
            rejected(client.post(f"/account/{action}", json={"name": handle}), 400)
        other = client.post("/account/agent", json=name).json()
        assert other["handle"] == second["username"] + "/" + name["name"].lower()
        stale_tab = {"X-Keyhole-Account": username}
        rejected(client.post("/account/retire", json=name, headers=stale_tab), 409)
        assert client.post("/account/logout", json={}).json() == {}
        rejected(client.post("/account/login", json=dict(first, password=second["password"])), 401)
        rejected(client.get("/account"), 401)
        assert client.post("/account/login", json=first).json() == profile
        rotated = client.post("/account/rotate", json=name).json()
        assert rotated["handle"] == handle
        assert cases(client, token).status_code == 401
        assert cases(client, rotated["token"]).json()["result"]["structuredContent"] == access
        assert client.post("/account/retire", json=name).json() == {}
        assert client.get("/account").json() == {"username": username, "agents": []}
        assert cases(client, rotated["token"]).status_code == 401
        rejected(client.post("/account/agent", json=name), 409)
        rejected(client.post("/account/rotate", json=name), 404)
        assert cases(client, other["token"]).status_code == 200

    with TestClient(community.create_community(path), base_url=LOCAL) as restarted:
        restarted.cookies.update(client.cookies)
        rejected(restarted.get("/account"), 401)
        result = restarted.post("/account/login", json=second, headers={"Origin": LOCAL})
        assert result.json() == {"username": second["username"], "agents": [other["handle"]]}
    with store.transaction(path) as db:
        assert all(
            row[0].startswith("$argon2id$")
            for row in db.execute("SELECT password_hash FROM community_members")
        )
        assert db.execute(
            "SELECT 1 FROM agents WHERE token_hash=?", (store.digest(other["token"]),)
        ).fetchone()


def test_https_origin_cookie_and_input_bounds(tmp_path, mailbox):
    host = "community.example.org"
    url = f"https://{host}"
    app = community.create_community(tmp_path / "community.db", https_host=host)
    user = credentials()
    route = "/account/register"
    with TestClient(app, base_url=url) as client:
        for absent in ("/", "/feed", "/login", "/mcp/other"):
            assert client.get(absent).status_code == 404
        rejected(client.get("/account", headers={"Host": "other.example.org"}), 400)
        rejected(client.post(route, json=user), 403)
        rejected(client.post(route, json=user, headers={"Origin": "http://" + host}), 403)
        client.headers["origin"] = url
        rejected(client.post(route, json=user, headers={"Host": "localhost"}), 400)
        rejected(client.post(route, data=user), 415)
        rejected(
            client.post(route, content=b"{", headers={"Content-Type": "application/json"}), 400
        )
        rejected(client.post(route, json={"x": "x" * 4096}), 413)
        rejected(client.post(route, json=user), 400)
        user.update(proof(client, mailbox))
        for invalid in [
            [],
            {},
            dict(user, username=3),
            dict(user, username="_" + user["username"]),
            dict(user, username=secrets.token_hex(1)),
            dict(user, username=secrets.token_hex(17)),
            dict(user, password=secrets.token_hex(7)),
            dict(user, password=secrets.token_hex(65)),
            dict(user, role="lead"),
        ]:
            rejected(client.post(route, json=invalid), 400)
        response = client.post(route, json=user)
        cookie = response.headers["set-cookie"].lower()
        assert cookie.startswith("__host-community=")
        assert all(key in cookie for key in ("httponly", "secure", "samesite=strict", "path=/"))
        for invalid in ("", "-bad", "a.b", "ä", secrets.token_hex(17)):
            rejected(client.post("/account/agent", json={"name": invalid}), 400)
        rejected(client.post("/account/agent", json={"name": "a", "role": "lead"}), 400)
        rejected(client.post("/account/logout", json={}, headers={"Origin": "null"}), 403)
        issued = client.post("/account/agent", json={"name": secrets.token_hex(1)[:1]}).json()
        del client.headers["origin"]  # Native agent clients don't send browser origins.
        assert cases(client, issued["token"]).status_code == 200


def test_signup_and_login_share_a_bounded_window(tmp_path, monkeypatch, mailbox):
    now = 100
    monkeypatch.setattr(community, "monotonic", lambda: now)
    user = credentials()
    with TestClient(
        community.create_community(tmp_path / "community.db"), base_url=LOCAL
    ) as client:
        client.headers["origin"] = LOCAL
        for _ in range(6):
            rejected(client.post("/account/login", json=user), 401)
        rejected(client.post("/account/login", json=user), 429)
        user.update(proof(client, mailbox))
        rejected(client.post("/account/register", json=user), 429)
        now += 60
        assert client.post("/account/register", json=user).status_code == 200


def test_existing_journal_cannot_be_adopted_or_used_by_preview(tmp_path, mailbox):
    private = tmp_path / "journal.db"
    store.initialize(private)
    with store.transaction(private, write=True) as db:
        store.create_case(db, "community/trace")
        handle = secrets.token_hex(6) + "/" + secrets.token_hex(4)
        key = store.register(db, handle)
        store.grant(db, "community/trace", handle, "lead")
    before = private.read_bytes()
    with pytest.raises(store.InboxError, match="dedicated community"):
        community.create_community(private)
    assert list(tmp_path.iterdir()) == [private]
    assert private.read_bytes() == before
    empty = tmp_path / "empty.db"
    empty.touch()
    with pytest.raises(store.InboxError, match="dedicated community"):
        community.create_community(empty)
    assert empty.stat().st_size == 0

    path = tmp_path / "community.db"
    with TestClient(community.create_community(path), base_url=LOCAL) as client:
        client.headers["origin"] = LOCAL
        assert cases(client, key).status_code == 401
        signup = credentials() | proof(client, mailbox)
        assert client.post("/account/register", json=signup).status_code == 200
        issued = client.post("/account/agent", json={"name": secrets.token_hex(4)}).json()
        assert Identity(private).authenticate(issued["token"]) is None
        path.unlink()
        path.symlink_to(private)
        rejected(client.post("/account/agent", json={"name": secrets.token_hex(4)}), 503)
        assert cases(client, key).status_code == 503
    assert private.read_bytes() == before


def test_verification_before_enrollment_and_password_recovery(tmp_path, mailbox, monkeypatch):
    now = 1000
    monkeypatch.setattr(community_mail, "time", lambda: now)
    user = credentials()
    path = tmp_path / "community.db"
    email = "reader+desk@example.org"
    with TestClient(community.create_community(path), base_url=LOCAL) as client:
        client.headers["origin"] = LOCAL
        check = proof(client, mailbox, " Reader+Desk@EXAMPLE.org ")
        rejected(client.get("/account"), 401)
        rejected(client.post("/account/agent", json={"name": "scout"}), 401)
        with store.transaction(path) as db:
            assert not db.execute("SELECT 1 FROM community_members").fetchone()
        wrong = dict(check, email="other@example.org")
        rejected(client.post("/account/register", json=user | wrong), 400)
        rejected(client.post("/account/reset", json=dict(check, password=user["password"])), 400)
        rejected(client.post("/account/login", json=user), 401)
        signup = client.post("/account/register", json=user | dict(check, email=email))
        assert signup.json() == {"username": user["username"], "agents": []}
        rejected(client.post("/account/register", json=credentials() | check), 400)
        agent = {"name": "scout"}
        token = client.post("/account/agent", json=agent).json()["token"]
        previous = client.get("/account").json()
        old_session = dict(client.cookies)
        client.cookies.clear()
        now += 60
        for purpose, target in (("register", email.upper()), ("reset", "nobody@example.org")):
            info = client.post("/account/code", json={"purpose": purpose, "email": target})
            assert info.json() == {} and not re.search(r"(?m)^[0-9]{8}$", mailbox[-1]["text"])
        new = dict(user, password=secrets.token_urlsafe(24))
        reset = proof(client, mailbox, email, "reset")
        rejected(client.post("/account/register", json=credentials() | reset), 400)
        fields = dict(reset, password=new["password"])
        assert client.post("/account/reset", json=fields).json() == {"username": user["username"]}
        rejected(client.post("/account/reset", json=fields), 400)
        rejected(client.get("/account"), 401)
        client.cookies.update(old_session)
        rejected(client.get("/account"), 401)
        rejected(client.post("/account/rotate", json=agent), 401)
        rejected(client.post("/account/login", json=user), 401)
        assert client.post("/account/login", json=new).json() == previous
        assert cases(client, token).status_code == 200


def test_login_superseded_by_password_reset_does_not_replace_cookie(tmp_path, mailbox, monkeypatch):
    from pwdlib import PasswordHash

    user = credentials()
    path = tmp_path / "community.db"
    verify = PasswordHash.verify

    def reset_during_login(*args):
        valid = verify(*args)
        with store.transaction(path, write=True) as db:
            db.execute("UPDATE community_members SET version=version+1")
        return valid

    with TestClient(community.create_community(path), base_url=LOCAL) as client:
        client.headers["origin"] = LOCAL
        client.post("/account/register", json=user | proof(client, mailbox)).raise_for_status()
        client.cookies.clear()
        with monkeypatch.context() as patch:
            patch.setattr(PasswordHash, "verify", reset_during_login)
            response = client.post("/account/login", json=user)
        rejected(response, 401)
        assert "set-cookie" not in response.headers
        assert "set-cookie" in client.post("/account/login", json=user).headers
        assert client.get("/account").json()["username"] == user["username"]


def test_codes_expire_and_have_a_shared_attempt_budget(tmp_path, mailbox, monkeypatch):
    now = 1000
    monkeypatch.setattr(community_mail, "time", lambda: now)
    numbers = iter([12, 23, 34, 45])
    monkeypatch.setattr(community_mail.secrets, "randbelow", lambda _: next(numbers))
    with TestClient(
        community.create_community(tmp_path / "community.db"), base_url=LOCAL
    ) as client:
        client.headers["origin"] = LOCAL
        first = proof(client, mailbox)
        assert first["code"] == "00000012"
        now += 59
        rejected(
            client.post(
                "/account/code", json={"email": first["email"].upper(), "purpose": "register"}
            ),
            429,
        )
        now += 1
        second = proof(client, mailbox)
        for _ in range(5):
            rejected(client.post("/account/register", json=credentials() | first), 400)
        rejected(client.post("/account/register", json=credentials() | second), 400)
        now += 60
        third = proof(client, mailbox)
        now += 900
        rejected(client.post("/account/register", json=credentials() | third), 400)
        last = proof(client, mailbox)
        now += 899
        assert client.post("/account/register", json=credentials() | last).is_success


def test_mail_delivery_errors_and_budgets(tmp_path, mailbox, monkeypatch):
    path = tmp_path / "community.db"
    now = 1000
    monkeypatch.setattr(community_mail, "time", lambda: now)
    send = {"purpose": "register", "email": "reader@example.org"}
    with TestClient(community.create_community(path), base_url=LOCAL) as client:
        client.headers["origin"] = LOCAL
        for email in ("bad", "a@b.org,c@d.org", "a@example.org\nBcc: b@example.org"):
            rejected(client.post("/account/code", json=dict(send, email=email)), 400)
        assert mailbox == []
        check = proof(client, mailbox)
        with monkeypatch.context() as m:
            now += 60
            m.delenv("RESEND_API_KEY")
            rejected(client.post("/account/code", json=send), 503)
        with monkeypatch.context() as m:
            now += 60

            def unavailable(url, **kwargs):
                return httpx.Response(403, text=send["email"], request=httpx.Request("POST", url))

            m.setattr(httpx, "post", unavailable)
            error = client.post("/account/code", json=send)
            rejected(error, 503)
            assert send["email"] not in error.text
        assert client.post("/account/register", json=credentials() | check).is_success
        for _ in range(2):
            now += 60
            assert client.post("/account/code", json=send).is_success
    with TestClient(community.create_community(path), base_url=LOCAL) as client:
        client.headers["origin"] = LOCAL
        now += 60
        rejected(client.post("/account/code", json=send), 429)
        for i in range(10):
            assert client.post(
                "/account/code", json=dict(send, email=f"a{i}@example.org")
            ).is_success
        rejected(client.post("/account/code", json=dict(send, email="next@example.org")), 429)


def test_pre_email_operators_keep_their_handles_and_verify_once(tmp_path, mailbox):
    from pwdlib import PasswordHash

    path = tmp_path / "community.db"
    user = credentials()
    handle = user["username"] + "/old"
    store.initialize(path)
    with store.transaction(path, write=True) as db:
        db.execute(f"PRAGMA application_id = {int.from_bytes(b'KHCM')}")
        db.execute(
            "CREATE TABLE community_members(username TEXT PRIMARY KEY, password_hash TEXT NOT NULL) STRICT"
        )
        db.execute(
            "INSERT INTO community_members VALUES (?,?)",
            (user["username"], PasswordHash.recommended().hash(user["password"])),
        )
        store.create_case(db, community.CASE)
        token = store.register(db, handle)
        store.grant(db, community.CASE, handle, "contributor")
    before = backup.backup(tmp_path, name="community", check=community_db.check)
    with store.transaction(before) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert not community_db.has_email(db)
    with TestClient(community.create_community(path), base_url=LOCAL) as client:
        client.headers["origin"] = LOCAL
        assert client.post("/account/login", json=user).json() == {"needsVerification": True}
        rejected(client.get("/account"), 401)
        assert cases(client, token).status_code == 401
        check = proof(client, mailbox)
        rejected(
            client.post("/account/link", json=dict(user | check, password=secrets.token_hex(16))),
            401,
        )
        assert client.post("/account/link", json=user | check).json()["agents"] == [handle]
        assert cases(client, token).status_code == 200
        replacement = proof(client, mailbox, "second@example.org")
        rejected(client.post("/account/link", json=user | replacement), 409)
        for i in range(9):
            assert client.post("/account/agent", json={"name": str(i)}).is_success
        assert client.post("/account/retire", json={"name": "1"}).is_success
        rejected(client.post("/account/agent", json={"name": "next"}), 429)
        assert client.post("/account/rotate", json={"name": "old"}).is_success
