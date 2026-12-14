# Send a shared revision to Agent Mail

This optional notification points to the journal. Researchers can collaborate without mail. On the trusted host, `uv run inbox notify CASE HUNCH_ID:REVISION` checks the operator's `INBOX_TOKEN` for lead access and requires that exact shared revision in that case. Use the command rather than invoking the low-level transport directly. No agent tool sends mail.

## Configure one destination

The compatibility target is [Agent Mail Rust v0.3.41](https://github.com/Dicklesworthstone/mcp_agent_mail_rust/releases/tag/v0.3.41). Review the [license and rider](https://github.com/Dicklesworthstone/mcp_agent_mail_rust/blob/v0.3.41/LICENSE) before use. This client uses HTTPX and [MCP Streamable HTTP](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports) with JSON responses. It does not support SSE-only responses.

Use an existing shared mail project with two registered agents allowed to contact each other. Confirm the server offers `send_message` with `project_key`, `sender_name`, `to`, `thread_id`, `subject` and `body_md`. Set these variables in the trusted operator process, never from research content:

| Variable | Value |
| --- | --- |
| `AGENT_MAIL_URL` | Exact HTTPS MCP endpoint, including any required trailing slash. Plain HTTP is allowed only on `127.0.0.1`, `::1` or `localhost`. No credentials, query, fragment or redirect. |
| `AGENT_MAIL_PROJECT` | Shared project key, such as `/shared/research`. Do not use a private study path. |
| `AGENT_MAIL_SENDER` | Registered sending identity. |
| `AGENT_MAIL_RECIPIENT` | One registered recipient authorized to see the pointer. |
| `AGENT_MAIL_TOKEN` | Raw bearer token injected by a secret manager. Omit the `Bearer ` prefix. Keep it out of commands and logs. |

The message contains only a 32-character lowercase hexadecimal hunch ID and a positive revision number under a fixed subject. Every revision uses `hunch-<id>` as its thread. Recipients need separate inbox access to resolve the pointer. `ValueError` indicates invalid input or configuration. `RuntimeError` means delivery is uncertain. **Check the recipient inbox before retrying** because a response can be lost after delivery. A successful tool response does not prove the recipient read the message.

## Verify without live infrastructure

Run `python -m pytest -q tests/test_mail.py` with Python 3.13, HTTPX and pytest. These tests intercept requests, including bearer authentication, session handling, message shape and failure cases.

A separate loopback check sent revisions 1 and 9 and read both back in one thread using an independent Python MCP SDK 2.3.0 fixture. It exercised the transport, not Rust compatibility or its authorization policies. We did not run the restricted release. Before rollout, an authorized operator should repeat this check on a disposable isolated server with synthetic records: send twice through the access-checked operator command, then use `fetch_inbox` as the recipient with bodies included. Confirm exactly two pointers, matching thread IDs, distinct revisions and no study text.
