#!/usr/bin/env bash
# Stops the worker cleanly: it finishes the analysis it is in the middle of,
# posts that result, and exits. No model run is thrown away.
#
#   ./deploy/wsl/stop.sh                   stop now; a reboot starts it again
#   ./deploy/wsl/stop.sh --keep-stopped    stay down over reboots, until resume.sh
#   ./deploy/wsl/stop.sh --keep-stopped "freeing the GPU for a demo"
#
# The default is deliberately NOT sticky. `systemctl stop` is what people mean
# by "stop", and the service stays `enabled`, so the next boot brings it back.
# Use --keep-stopped when you want it to stay down across a restart -- before a
# Windows update, say -- which needs the stop file, because systemd would
# otherwise start it again the moment the distro boots.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
UNIT=gogig-ai-worker.service

KEEP=0
WORDS=()
for arg in "$@"; do
  case "$arg" in
    --keep-stopped|--until-resumed) KEEP=1 ;;
    # Was the old name for today's default. Accepted so existing habits and
    # notes keep working, rather than silently doing the opposite.
    --now) echo "note: --now is the default now; nothing extra to do." ;;
    -h|--help) sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \?//'; exit 0 ;;
    -*) echo "unknown option: $arg" >&2; exit 2 ;;
    # Collected, not assigned: an unquoted reason arrives as several words, and
    # overwriting would keep only the last one.
    *) WORDS+=("$arg") ;;
  esac
done
if [[ ${#WORDS[@]} -gt 0 ]]; then
  REASON="${WORDS[*]}"
else
  REASON="stopped by ${USER} at $(date '+%Y-%m-%d %H:%M')"
fi

if [[ $KEEP -eq 1 ]]; then
  # Stops it STARTING as well, which is the only way to survive a reboot while
  # the unit is still enabled.
  mkdir -p "$REPO/logs"
  printf '%s\n' "$REASON" > "$REPO/logs/STOP"
  echo "Wrote $REPO/logs/STOP"
  echo "  reason: $REASON"
fi

# SIGTERM, which on Linux reaches loop.request_stop -- so this waits for the
# current analysis rather than killing it. TimeoutStopSec=900 in the unit is the
# ceiling before systemd gives up and SIGKILLs.
echo "Asking it to stop (waits for the analysis in hand, up to 15 min)..."
sudo systemctl stop "$UNIT"
echo "Stopped."
echo

if [[ $KEEP -eq 1 ]]; then
  echo "It will stay down, including after a reboot, until:"
  echo "  $REPO/deploy/wsl/resume.sh"
else
  echo "A reboot will start it again (the service is still enabled)."
  echo "Start it now without rebooting:"
  echo "  sudo systemctl start $UNIT"
  echo "To keep it down over a reboot instead: $0 --keep-stopped"
fi
