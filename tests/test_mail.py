import json
import traceback

import httpx
import pytest

from research_inbox.mail import notify

ITEM = "0123456789abcdef0123456789abcdef"
URL = "https://mail.example.invalid/mcp/"


@pytest.fixture
def mailbox(monkeypatch):
    monkeypatch.setenv("AGENT_MAIL_URL", URL)
    monkeypatch.setenv("AGENT_MAIL_TOKEN", "test-only-token")
    monkeypatch.setenv("AGENT_MAIL_PROJECT", "/shared")
    monkeypatch.setenv("AGENT_MAIL_SENDER", "BlueHill")
    monkeypatch.setenv("AGENT_MAIL_RECIPIENT", "GreenLake")
    calls = []
    replies = []

    def handle(request):
        assert request.method == "POST" and str(request.url) == URL
        assert request.headers["authorization"] == "Bearer test-only-token"
        message = json.loads(request.content)
        assert message["jsonrpc"] == "2.0"
        calls.append(message)
        if message["method"] == "initialize":
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "fixture"},
                json={
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {"protocolVersion": "2025-03-26"},
                },
            )
        assert request.headers["Mcp-Session-Id"] == "fixture"
        assert request.headers["MCP-Protocol-Version"] == "2025-03-26"
        if message["method"] == "notifications/initialized":
            assert "id" not in message
            return httpx.Response(202)
        assert message["method"] == "tools/call"
        if replies:
            reply = replies.pop()
            if isinstance(reply, Exception):
                raise reply
            return reply
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {"content": [{"type": "text", "text": "ok"}]},
            },
        )

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(handle), **kw),
    )
    return calls, replies


def test_only_one_pointer_per_explicit_call(mailbox, capsys):
    calls, _ = mailbox
    for item, revision in [(ITEM, 1), (ITEM, 23), ("a" * 32, 1)]:
        assert not calls
        assert notify(item, revision) is None
        assert [c["method"] for c in calls] == [
            "initialize",
            "notifications/initialized",
            "tools/call",
        ]
        assert calls[-1]["params"] == {
            "name": "send_message",
            "arguments": {
                "project_key": "/shared",
                "sender_name": "BlueHill",
                "to": ["GreenLake"],
                "thread_id": f"hunch-{item}",
                "subject": "Shared hunch revision",
                "body_md": f"Hunch `{item}`, revision {revision}.",
            },
        }
        calls.clear()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "item,revision",
    [
        (ITEM + "\nprivate", 1),
        (ITEM.upper(), 1),
        (None, 1),
        (ITEM, True),
        (ITEM, 0),
        (ITEM, 1.5),
        (ITEM, "1"),
    ],
)
def test_rejects_non_pointers(mailbox, item, revision):
    with pytest.raises(ValueError):
        notify(item, revision)
    assert not mailbox[0]


@pytest.mark.parametrize(
    "key,value",
    [
        ("TOKEN", ""),
        ("TOKEN", "private\nheader"),
        ("RECIPIENT", " "),
        ("URL", "https://mail.invalid/mcp/?token=private"),
        ("URL", "https://private@mail.invalid/mcp/"),
        ("URL", "http://mail.invalid/mcp/"),
    ],
)
def test_bad_configuration_stays_local(mailbox, monkeypatch, key, value):
    monkeypatch.setenv("AGENT_MAIL_" + key, value)
    with pytest.raises(ValueError) as error:
        notify(ITEM, 1)
    assert "private" not in str(error.value)
    assert not mailbox[0]


@pytest.mark.parametrize(
    "reply",
    [
        httpx.ReadTimeout("test-only-token"),
        httpx.Response(307, headers={"location": "https://other.invalid/"}),
        httpx.Response(401, text="test-only-token"),
        httpx.Response(200, text="test-only-token"),
        httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 2, "error": {"message": "test-only-token"}},
        ),
        httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "result": {"isError": True, "content": []},
            },
        ),
        httpx.Response(200, json={"jsonrpc": "2.0", "id": 3, "result": {"content": []}}),
    ],
)
def test_delivery_unconfirmed_no_retry_or_disclosure(mailbox, reply, capsys, caplog):
    calls, replies = mailbox
    replies.append(reply)
    with pytest.raises(RuntimeError, match="unconfirmed") as error:
        notify(ITEM, 1)
    assert len(calls) == 3
    assert "test-only-token" not in "".join(traceback.format_exception(error.value)) + caplog.text
    assert capsys.readouterr() == ("", "")
