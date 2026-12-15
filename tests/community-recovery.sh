# Runs only inside the disposable CI container, with two empty tmpfs mounts.
umask 077
export RESTIC_REPOSITORY=/tmp/archive
RESTIC_PASSWORD=$(python -c 'import secrets; print(secrets.token_hex())')
export RESTIC_PASSWORD
restic --no-cache init
python -m deploy.community_db init /data
# Start at the retention boundary, with one separately tagged snapshot outside it.
for day in 01 02 03 04 05 06 07; do
    restic --no-cache backup --quiet --stdin --stdin-filename community.db --host keyhole-community \
        --tag keyhole-community --time "2020-01-$day 00:00:00" < /data/community.db
done
restic --no-cache backup --quiet --stdin --stdin-filename community.db --host keyhole-community \
    --tag manual --time '2019-12-31 00:00:00' < /data/community.db
# A scheduled job can coincide with a pre-upgrade run. Neither may lose its upload.
python -m deploy.community_db backup /data --upload &
scheduled=$!
python -m deploy.community_db backup /data --upload
wait "$scheduled"
restic --no-cache snapshots --json | python -c '
import json, sys
copies = json.load(sys.stdin)
assert len(copies) == 8 and any(s["tags"] == ["manual"] for s in copies)
assert not any(s["time"].startswith(("2020-01-01", "2020-01-02")) for s in copies)
'
restic --no-cache check --read-data
restic --no-cache dump --host keyhole-community --tag keyhole-community latest /community.db > /tmp/point.db
set -- /data/backups/community-*.db
test "$#" -eq 2
cmp "$2" /tmp/point.db
python -m deploy.community_db restore /tmp/recovered /tmp/point.db
python -m deploy.community_db backup /tmp/recovered
