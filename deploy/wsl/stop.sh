#!/usr/bin/env bash
# Stops the worker cleanly: it finishes the analysis it is in the middle of,
# posts that result, and exits. No model run is thrown away.
#
#   ./deploy/wsl/stop.sh                      stop until resume.sh
#   ./deploy/wsl/stop.sh --now                stop this run, come back on reboot
#   ./deploy/wsl/stop.sh "freeing the GPU"    leave a note for whoever looks
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
UNIT=gogig-ai-worker.service

NOW=0
REASON="stopped by ${USER} at $(date '+%Y-%m-%d %H:%M')"
for arg in "$@"; do
  case "$arg" in
    --now) NOW=1 ;;
    *)     REASON="$arg" ;;
  esac
done

if [[ $NOW -eq 0 ]]; then
  # The stop file also stops it STARTING, so this survives a reboot. Without
  # it, systemd would bring the worker straight back when the distro next boots.
  mkdir -p "$REPO/logs"
  printf '%s\n' "$REASON" > "$REPO/logs/STOP"
  echo "Wrote $REPO/logs/STOP"
  echo "  reason: $REASON"
fi

# SIGTERM, which on Linux reaches loop.request_stop -- so this waits for the
# current analysis rather than killing it. TimeoutStopSec=900 in the unit is
# the ceiling before systemd gives up and SIGKILLs.
echo "Asking it to stop (waits for the analysis in hand, up to 15 min)..."
sudo systemctl stop "$UNIT"
echo "Stopped."

if [[ $NOW -eq 0 ]]; then
  echo
  echo "It will not start again -- including after a reboot -- until:"
  echo "  $REPO/deploy/wsl/resume.sh"
else
  echo
  echo "No stop file written, so systemd will start it again on the next boot."
  echo "Start it now with: sudo systemctl start $UNIT"
fi
