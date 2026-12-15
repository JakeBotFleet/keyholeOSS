#!/bin/sh
# Capture a committed SQLite snapshot before contacting the off-host repository.
set -eu
umask 077
snapshot=$(python -m deploy.community_db backup /data)
# One history for retention and recovery, independent of the one-shot container ID.
restic --no-cache backup --stdin --stdin-filename community.db \
    --host keyhole-community --tag keyhole-community < "$snapshot"
restic --no-cache forget --host keyhole-community --tag keyhole-community \
    --path /community.db --keep-last 7 --prune
