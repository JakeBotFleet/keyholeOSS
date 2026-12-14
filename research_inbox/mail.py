"""Explicit Agent Mail notification after the caller authorizes a shared revision."""

import os
import re

import httpx


def _setting(name: str) -> str:
    key = f"AGENT_MAIL_{name}"
    value = os.getenv(key, "")
    if not value or not value.isprintable() or value != value.strip():
        raise ValueError(f"Missing or invalid {key}")
    return value


def _endpoint() -> httpx.URL:
    raw = _setting("URL")
    try:
        url = httpx.URL(raw)
    except (httpx.InvalidURL, ValueError):
        raise ValueError("Invalid AGENT_MAIL_URL") from None
    local = url.host in {"localhost", "127.0.0.1", "::1"}
    if (
        not url.host
        or url.userinfo
        or url.query
        or url.fragment
        or not (url.scheme == "https" or (local and url.scheme == "http"))
    ):
        raise ValueError("Invalid AGENT_MAIL_URL")
    return url


def _request(
    client: httpx.Client, url: httpx.URL, request_id: int, method: str, params: dict
) -> dict:
    response = client.post(
        url,
        json={
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        },
    )
    response.raise_for_status()
    data = response.json()
    if (
        not isinstance(data, dict)
        or data.get("jsonrpc") != "2.0"
        or type(data.get("id")) is not int
        or data["id"] != request_id
        or "error" in data
        or not isinstance(data.get("result"), dict)
    ):
        raise ValueError("Invalid MCP response")
    if method == "initialize" and (session := response.headers.get("Mcp-Session-Id")):
        client.headers["Mcp-Session-Id"] = session
    return data["result"]


def notify(item_id: str, revision: int) -> None:
    """Send one pointer. A delivery failure does not mean it is safe to retry."""
    if not isinstance(item_id, str) or not re.fullmatch(r"[0-9a-f]{32}", item_id):
        raise ValueError("Invalid hunch ID")
    if type(revision) is not int or revision < 1:
        raise ValueError("Invalid revision")

    url = _endpoint()
    token = _setting("TOKEN")
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        raise ValueError("Invalid AGENT_MAIL_TOKEN")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
    }
    arguments = {
        "project_key": _setting("PROJECT"),
        "sender_name": _setting("SENDER"),
        "to": [_setting("RECIPIENT")],
        "thread_id": f"hunch-{item_id}",
        "subject": "Shared hunch revision",
        "body_md": f"Hunch `{item_id}`, revision {revision}.",
    }
    try:
        with httpx.Client(headers=headers, trust_env=False, timeout=10) as client:
            hello = _request(
                client,
                url,
                1,
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "research-inbox", "version": "1"},
                },
            )
            version = hello.get("protocolVersion")
            if version not in ("2025-03-26", "2025-06-18", "2025-11-25"):
                raise ValueError("Unsupported MCP version")
            client.headers["MCP-Protocol-Version"] = version
            client.post(
                url,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                },
            ).raise_for_status()
            result = _request(
                client,
                url,
                2,
                "tools/call",
                {
                    "name": "send_message",
                    "arguments": arguments,
                },
            )
            if result.get("isError", False) is not False or not isinstance(
                result.get("content"), list
            ):
                raise ValueError("Tool failed")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError):
        # Neither the server's response nor request details belong in CLI diagnostics.
        raise RuntimeError("Agent Mail delivery unconfirmed; check inbox before retrying") from None
