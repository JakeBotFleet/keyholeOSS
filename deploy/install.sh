#!/usr/bin/env bash
# Run from a clean release directory as the Ubuntu operator, with uv and sudo.
set -euo pipefail
host=${1:?Supply the protected HTTPS hostname}
release=${2:?Supply the release commit SHA}
[[ "$host" =~ ^([a-z0-9-]+\.)+[a-z]+$ && "$release" =~ ^[a-f0-9]{40}$ ]]
base=/opt/research-inbox
dir=$base/releases/$release
state=/var/lib/research-inbox
sudo install -d "$base"
exec 8<"$base"
flock -n 8
case ${3:-upgrade} in
    --init)
        if [[ -L "$base/current" || -e /etc/research-inbox.env ]] || sudo test -e "$state"; then
            echo 'Existing installation or state directory. Refusing to initialize.' >&2
            exit 1
        fi ;;
    upgrade)
        if ! sudo test -s "$state/journal.db"; then
            echo 'Missing or empty journal. Check the volume or recover from backup.' >&2
            exit 1
        fi
        if ! sudo grep -Fxq "INBOX_HTTPS_HOST=$host" /etc/research-inbox.env; then
            echo 'Check the existing host configuration before upgrading.' >&2
            exit 1
        fi
        if sudo test -f /etc/research-dashboard.env && ! sudo grep -q '^INBOX_CASE=.' /etc/research-dashboard.env; then
            echo 'Set INBOX_CASE to the existing Desk case in /etc/research-dashboard.env before upgrading.' >&2
            exit 1
        fi ;;
    *) echo 'Expected --init for a new installation or upgrade.' >&2; exit 1 ;;
esac
if ! id research-inbox >/dev/null 2>&1; then
    sudo useradd --system --home-dir "$state" --shell /usr/sbin/nologin research-inbox
fi
sudo install -d -o "$(id -un)" "$base/releases" "$base/python" "$base/screens"
if [[ ! -e "$dir/.installed" ]]; then
    mkdir -p "$dir"
    cp -R LICENSE pyproject.toml uv.lock research_inbox deploy "$dir/"
    UV_PYTHON_INSTALL_DIR="$base/python" uv sync --directory "$dir" --python 3.13 --managed-python --frozen --no-dev --no-editable
    touch "$dir/.installed"
fi
if [[ ${3:-upgrade} == --init ]]; then
    sudo install -d -o research-inbox -g research-inbox -m 0700 "$state"
    sudo -u research-inbox "$dir/.venv/bin/inbox" --db "$state/journal.db" create lab/harbor
    printf 'INBOX_HTTPS_HOST=%s\n' "$host" | sudo tee /etc/research-inbox.env >/dev/null
else
    sudo -u research-inbox bash -c 'cd "$HOME" && /usr/bin/python3 "$1"' _ "$dir/deploy/backup.py"
fi
bash "$dir/deploy/screens.sh" "$release"
sudo install -m 0644 "$dir"/deploy/research-*.{service,timer} /etc/systemd/system/
sudo ln -sfn "$dir" "$base/new"
sudo mv -Tf "$base/new" "$base/current"
sudo systemctl daemon-reload
sudo systemctl enable research-inbox.service research-backup.timer
sudo systemctl restart research-inbox.service research-backup.timer
sudo systemctl try-restart research-dashboard.service
sudo systemctl start research-backup.service
