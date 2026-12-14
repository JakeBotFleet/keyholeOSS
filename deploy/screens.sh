#!/usr/bin/env bash
# Switch just the static viewer. No journal, Python install or service restart.
set -euo pipefail
release=${1:?Supply the release commit SHA}
[[ "$release" =~ ^[a-f0-9]{40}$ ]]
base=/opt/research-inbox
dir=$base/screens/$release
web=$(dirname "$0")/../research_inbox/web
for file in index.html login.html keyhole.svg desk.css desk.js case.mjs; do
    test -s "$web/$file"
done
exec 9<"$base/screens"
flock -n 9
if [[ ! -d "$dir" ]]; then
    stage=$(mktemp -d "$base/screens/.stage.XXXXXXXX")
    trap 'rm -rf "$stage"' EXIT
    cp -R "$web/." "$stage/"
    chmod 755 "$stage"
    mv -T "$stage" "$dir"
else
    diff -qr "$web" "$dir"
fi
ln -sfn "$dir" "$base/screens/.next"
mv -Tf "$base/screens/.next" "$base/screens/live"
