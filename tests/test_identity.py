import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from research_inbox import cli, store
from research_inbox.auth import Identity
from research_inbox.server import create_app


def test_restart_and_rotate_without_changing_handle_or_case(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("INBOX_ISSUER", raising=False)
    path = tmp_path / "lab.db"
    args = ["--db", str(path)]
    agent = "lab/researcher"
    cli.main([*args, "create", "lab/harbor"])
    cli.main([*args, "register", agent])
    first = capsys.readouterr().out.strip()
    assert first and first.encode() not in path.read_bytes()
    cli.main([*args, "grant", "lab/harbor", agent, "contributor"])
    with pytest.raises(SystemExit):
        cli.main([*args, "register", agent])
    cli.main([*args, "rotate", agent])
    replacement = capsys.readouterr().out.strip()
    app = create_app(Identity(path))
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        for headers in [
            {},
            {"Authorization": f"Bearer {first}"},
            {"Authorization": "Bearer invalid"},
        ]:
            assert client.post("/mcp", headers=headers).status_code == 401
        headers = {
            "Authorization": f"Bearer {replacement}",
            "Accept": "application/json, text/event-stream",
        }
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "list_cases", "arguments": {}},
        }
        result = client.post("/mcp", headers=headers, json=payload)
        assert result.json()["result"]["structuredContent"] == {
            "agent": agent,
            "cases": [{"investigation": "lab/harbor", "role": "contributor"}],
        }
        cli.main([*args, "retire", agent])
        assert client.post("/mcp", headers=headers, json=payload).status_code == 401
        with pytest.raises(SystemExit):
            cli.main([*args, "rotate", agent])
        with pytest.raises(SystemExit):
            cli.main([*args, "register", agent])


def test_private_proxy_requires_agent_and_exact_host_and_origin(tmp_path):
    path = tmp_path / "journal.db"
    store.initialize(path)
    with store.transaction(path, write=True) as db:
        token = store.register(db, "test/scout")
    host = "pilot.example.org"
    url = f"https://{host}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    app = create_app(Identity(path), https_host=host)
    with TestClient(app, base_url=url) as client:
        assert client.post("/mcp", json=payload).status_code == 401
        client.headers.update(headers)
        assert client.post("/mcp", json=payload, headers={"Origin": url}).status_code == 200
        wrong = "unrelated.example.org"
        assert client.post("/mcp", json=payload, headers={"Host": wrong}).status_code == 421
        bad = client.post("/mcp", json=payload, headers={"Origin": f"https://{wrong}"})
        assert bad.status_code == 403


@pytest.mark.parametrize(
    "host", ["https://host.example", "host.example/other", "host.example:80", "*.example.org"]
)
def test_cli_refuses_ambiguous_https_destinations(monkeypatch, host):
    monkeypatch.setenv("INBOX_HTTPS_HOST", host)
    with pytest.raises(store.InboxError, match="hostname"):
        cli.https_host()


def test_only_mapped_service_identity_in_the_configured_realm_and_audience(tmp_path, monkeypatch):
    path = tmp_path / "inbox.db"
    store.initialize(path)
    issuer = "https://id.example.org/realms/agents"
    identity = Identity(path, issuer)
    with store.transaction(path, write=True) as db:
        local = store.register(db, "local/lead")
        assert store.register(db, "field/scout", issuer=issuer, subject="worker-12") is None
        with pytest.raises(store.InboxError):
            store.register(db, "field/duplicate", issuer=issuer, subject="worker-12")
        with pytest.raises(store.InboxError):
            store.rotate(db, "field/scout")

    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = jwt.PyJWK.from_json(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    monkeypatch.setattr(identity.keys, "get_signing_key_from_jwt", lambda token: public)
    claims = {
        "iss": issuer,
        "aud": "research-inbox",
        "sub": "worker-12",
        "typ": "Bearer",
        "exp": int(time.time()) + 300,
        "preferred_username": "local/lead",
        "roles": ["lead"],
    }
    valid = jwt.encode(claims, signing_key, algorithm="RS256")
    assert identity.authenticate(valid) == "field/scout"
    assert identity.authenticate(local) is None
    assert Identity(path).authenticate(valid) is None
    for change in [
        {"iss": issuer + "-other"},
        {"sub": "unregistered"},
        {"aud": "account"},
        {"typ": "ID"},
        {"exp": 0},
        {"exp": None},
    ]:
        token = jwt.encode(claims | change, signing_key, algorithm="RS256")
        assert identity.authenticate(token) is None
    with store.transaction(path, write=True) as db:
        store.retire(db, "field/scout")
    assert identity.authenticate(valid) is None
