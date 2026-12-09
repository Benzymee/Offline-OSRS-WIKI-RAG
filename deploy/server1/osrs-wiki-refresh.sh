#!/usr/bin/env bash
# Pull the wiki archive on server1 and restart the API only when it changed.
# Installed as osrs-wiki-refresh.sh and run daily by osrs-wiki-refresh.timer.
set -euo pipefail

REPO=/opt/osrs-wiki

before=$(git -C "$REPO" rev-parse HEAD)
git -C "$REPO" pull --ff-only --quiet
after=$(git -C "$REPO" rev-parse HEAD)

if [ "$before" != "$after" ]; then
    systemctl restart osrs-wiki-api
    echo "updated $before -> $after; api restarted"
else
    echo "already at $after"
fi
