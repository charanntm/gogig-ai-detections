#!/usr/bin/env bash
# Clears the stop file and starts the worker again.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
UNIT=gogig-ai-worker.service

if [[ -e "$REPO/logs/STOP" ]]; then
  reason="$(cat "$REPO/logs/STOP" 2>/dev/null || true)"
  rm -rf "$REPO/logs/STOP"
  echo "Removed the stop file${reason:+ (was: $reason)}"
else
  echo "No stop file — nothing to clear."
fi

sudo systemctl start "$UNIT"
sleep 2
sudo systemctl --no-pager --lines=0 status "$UNIT" || true
echo
echo "Watch it: journalctl -u $UNIT -f"
