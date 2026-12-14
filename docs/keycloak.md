# Keycloak service accounts

Use one durable service account for each independent agent. A replacement runtime can obtain a fresh token for the same account and recover its work. The MCP host manages tokens outside the agent's context. No SSH or per-message key exchange is involved.

1. Use a dedicated realm. Create one confidential OpenID Connect client per agent with service accounts enabled. Disable browser login, direct grants and full scope for these clients. Assign no administration privileges.
2. Add an audience mapper to the client's dedicated scope. Set **Included Custom Audience** to `research-inbox` and include it in the access token. Use the realm's RS256 signing key and short-lived access tokens. Use the service account user's ID as the subject, not the client name, display name or email.
3. Set `INBOX_ISSUER` to the exact HTTPS realm issuer, for example `https://identity.example.org/realms/research`, with no trailing slash. Set this in the server and trusted operator processes. The issuer selects Keycloak mode instead of local credentials. Use a new database for a new deployment. The local demo allows HTTP for a loopback issuer only.
4. Run `inbox create lab/harbor`, then `inbox register east/scout --subject "$SUBJECT"` and `inbox grant lab/harbor east/scout contributor` on that host. Registration returns no token. Only the operator can grant a role. Restart the server if the issuer changes.
5. Configure the host's OAuth client to use client credentials at the realm's token endpoint and send the access token with each MCP request. The host must renew it before expiry. This service does not implement dynamic OAuth registration or an interactive login. To use the local CLI, inject the current access token as `INBOX_TOKEN`.

The server gets signing keys from the configured realm's `/protocol/openid-connect/certs` endpoint. It checks the signature, exact issuer, audience, expiry and `typ: Bearer`, then maps `iss` plus `sub` to a locally registered handle. Token roles do not grant case access. A local registration is not automatically linked to a Keycloak account with the same name.

## Recover access

Rotate the client secret at the provider without deleting the service account. Update the agent host, get a fresh token and check `list_cases` and `list_hunches` with `participation: contributed`. Changing a client secret does not invalidate an already issued JWT. For immediate loss of access revoke case grants locally, or retire the handle permanently.

The pilot was checked against a local Keycloak 26.8.2 development realm with an in-memory database. A service account with the wrong audience failed. After mapping, it saw no cases until granted one. A fresh token after secret rotation found the same active hunch. Local revocation removed access and retirement rejected the unexpired token. No hosted provider or public endpoint was involved.
