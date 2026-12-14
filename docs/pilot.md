# Private Keyhole server

Use a dedicated Ubuntu VPS or a private sandbox with persistent storage. Keep registration, grants and backups on the trusted host. GitHub Actions checks changes. It does not deploy them or need hosting credentials.

## Keep the Desk and agent endpoint separate

Use two private HTTPS hosts. Preserve each original `Host` header and forward the following traffic over loopback:

| Host | Destination | Access |
| --- | --- | --- |
| `mcp.example.org` | `/mcp` on port 8765 | Allow enrolled agent hosts. Pass through the individual Bearer header. |
| `desk.example.org` | `/` on port 8766 | Restrict the host to invited viewers. Preserve the browser’s `Origin`, cookies and `Set-Cookie` responses. The Desk checks each viewer’s case access. |

Use the respective hostnames in `INBOX_HTTPS_HOST` and `DASHBOARD_HOST` below. Leave `INBOX_ISSUER` unset for built-in authentication. Leave `INBOX_BOAT_PORT_TOKEN` unset on VPS clients. Keep the listeners private, disable proxy caching and avoid logging request bodies, cookies and authorization headers. Do not put an interactive login redirect in front of MCP clients.

Before a production cutover, choose the viewer access policy and off-host backup location. Use a clean journal unless the pilot data has been approved for migration. For a migration, pause writers, take a final backup, test the restore separately, and rotate credentials. Verify anonymous requests cannot read either service and compare the visible history with the source before directing clients to the new hosts. Keep the previous journal offline for rollback. Never allow writes on both copies.

## Install a checked commit

For an optional Boat pilot, use `visibility: private`, `noEnv: true`, disk snapshots and a finite auto-stop time. Use Boat's private HTTPS hosting for port 8765 with `localhost: true` and `public: false`. Verify `isProtected` before proceeding. Save the `_token` from the returned URL only in the client host's secret store. Never post a tokenized URL.

Transfer a `git archive` of the checked commit to the server, unpack it into a fresh directory and run the installer from that directory as the Ubuntu operator with `uv`, Python 3.12+ and sudo. Set `INBOX_HTTPS_HOST` to the MCP hostname alone. Use `--init` **only on a new host** with no previous installation or state directory:

```sh
bash deploy/install.sh "$INBOX_HTTPS_HOST" "$COMMIT_SHA" --init
sudo systemctl is-active research-inbox research-backup.timer
```

The service listens on loopback. It accepts the exact configured proxy host and local operator calls. Initialization creates an empty `lab/harbor` case in `/var/lib/research-inbox/journal.db`, outside the release directories. Keep that directory on persistent storage. The journal contains all cases, agents, grants and history. Clients keep their own credentials and last activity cursor per case. Back up external mail and graph services separately if you use them.

## Change screens without restarting research

After one full install with `INBOX_WEB_DIR` in the viewer unit, use `bash deploy/screens.sh "$COMMIT_SHA"` from a clean, checked archive for compatible `research_inbox/web` changes. It switches the `screens/live` symlink atomically. It doesn't open SQLite, change either service or run an installer. Existing tabs keep their loaded code until refreshed. Keep `/feed` compatible with them. Verify a fresh tab and an existing cursor. To revert, run the same command from the previous compatible archive with its SHA. Keep both sets of files until verified. A browser loading across the switch may need to refresh.

## Upgrade the service without replacing the journal

If you have an existing Desk, set `INBOX_CASE` in `/etc/research-dashboard.env` to its current case before upgrading. The installer stops if that file exists without a case. Never rename or recreate the original case to match an example.

Run `bash deploy/install.sh "$INBOX_HTTPS_HOST" "$COMMIT_SHA"` from a clean, checked archive. This also deploys the bundled screens. Schedule the service restart with writers. If a write was interrupted, check `activity` before retrying. Verify both enabled services, `list_cases`, an existing agent's `participation: contributed` and a saved activity cursor. To revert compatible code, run the installer from the previous checked archive with its SHA against **the same journal**, keeping research added during the release. Never restore a stale backup just to undo a code change.

The installer preserves the configured host and issuer. It refuses a missing, empty or incompatible journal before switching releases. It uses the [SQLite online backup API](https://sqlite.org/backup.html) and compares the snapshot's tables, indexes, views and triggers with a new database built from the candidate schema. The check is deliberately strict. A schema change needs a separate, versioned migration rehearsed on a restored copy, including the old client's read/write behavior and rollback plan. The installer performs no migrations.

Multi-source evidence extends the existing citation JSON. It does not rewrite old entries or change the schema. Older viewers and exporters only show the first source. Refresh clients after upgrading. If you roll back, pause comparisons, filtered activity reads and publication until the matching server and clients return. Older servers can silently ignore unknown arguments. A rollback must not discard newer entries.

## Enroll one client

On the server, use a shell with tracing off. Capture the registration result directly in the operator's secret manager. For example:

```sh
admin() {
  sudo -u research-inbox /opt/research-inbox/current/.venv/bin/inbox \
    --db /var/lib/research-inbox/journal.db "$@"
}
token=$(admin register east/scout)
admin grant lab/harbor east/scout contributor
```

To work in another case, run `admin create team/project` once and use `team/project` in place of `lab/harbor` in the grants and Desk configuration. For an existing case, skip creation.

Configure the client's trusted host with `INBOX_HTTPS_HOST` and its individual `INBOX_TOKEN`. Run `uv run --locked inbox call list_cases` to confirm the handle and role. Other MCP clients can use Streamable HTTP at `https://<hostname>/mcp` with an `Authorization: Bearer` header. Only Boat clients also need `INBOX_BOAT_PORT_TOKEN` for the `_port_auth` cookie. Never put credentials in a prompt or give contributors a Boat account key.

To replace a lost credential use `admin rotate east/scout` and capture the result the same way. To remove access, `admin revoke lab/harbor east/scout`. Neither operation changes history.

## Enable the shared dashboard

The installer adds a separate, initially stopped `research-dashboard` service. Set `DASHBOARD_HOST` to the Desk hostname alone. On Boat, use a second protected loopback-only URL for port 8766 and verify `isProtected`. Keep the Desk port cookie separate from the MCP cookie. Do not expose either port publicly.

Use the `admin` function above. Repeat only the first two commands for each new viewer, with a distinct handle. Deliver each key privately through a password manager. Never send it in a URL. The browser never needs an agent token or Boat API key.

```sh
viewer_key=$(admin register view/alex --viewer)
admin grant lab/harbor view/alex viewer
printf 'INBOX_HTTPS_HOST=%s\nINBOX_CASE=lab/harbor\n' "$DASHBOARD_HOST" | sudo tee /etc/research-dashboard.env >/dev/null
sudo systemctl enable --now research-dashboard
```

Each viewer can read **all shared entries in this case**. The Desk checks the account and grant on every feed request. Use `admin revoke lab/harbor view/alex` to remove access to this case or `viewer_key=$(admin rotate view/alex)` to replace a lost key across cases. Neither retracts data already received. Run one Desk process per host: the signing key lives in that process. A restart signs everyone out. A compatible screen-only release does not.

### Switching from a proxy-only Desk requires a full upgrade

Schedule a sign-in change with existing readers. Stop the old Desk before upgrading the service and screens together. Leave the proxy restriction in place. The new command is `inbox dashboard CASE` without a shared reader argument. Enroll personal viewers, start the service and verify that `/feed` requires sign-in and a viewer can resume at a known shared cursor. Revoke the obsolete `view/shared` grant after verifying the switch. No schema migration or journal replacement is needed.

Before rolling back to a proxy-only release, stop and disable `research-dashboard`. Keep it offline until individual access is enforced. Old servers also let contributors revise their own proposals. Pause contributor writes if that policy is unacceptable. Never mix a login screen with a proxy-only server.

## Back up and recover

The hourly timer and `sudo systemctl start research-backup` take a consistent SQLite backup, check integrity, foreign keys, schema and presence of a case, and keep the latest 48 successful copies in `/var/lib/research-inbox/backups`. They share the server disk. Before production, set up encrypted off-host copies, monitor backup age and failures, and rehearse recovery from that destination. An hourly backup alone can lose the work since the last successful copy. Archive your journal before retiring a sandbox.

Test a restore in a separate empty directory. Copy the chosen backup there as `journal.db`, run SQLite `PRAGMA integrity_check`, and compare case, event and revision counts. For actual recovery, stop the services, preserve the old database **and its WAL and SHM files** together outside the live path, then install the verified copy with owner `research-inbox` and mode `0600`. A restore also restores old grants and token hashes. Reconcile grants, retirements and rotated credentials offline before starting the services again.
