#!/usr/bin/env bash
# Everything you need to answer "is the worker working?" in one place.
#
#   ./deploy/wsl/status.sh
#
# Needs no sudo: every query here is read-only. Called by bat/worker-status.bat
# so the Windows side stays a one-line wrapper instead of a long, unreadable
# and untestable bash -lc string.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
UNIT=gogig-ai-worker.service
cd "$REPO"

hdr() { printf '\n\033[1m%s\033[0m\n' "$*"; }
row() { printf '  %-24s %s\n' "$1" "$2"; }

hdr "will it start at boot?  (want: enabled)"
for u in "$UNIT" ollama.service; do
  row "$u" "$(systemctl is-enabled "$u" 2>&1)"
done

hdr "is it running now?  (want: active)"
for u in "$UNIT" ollama.service; do
  row "$u" "$(systemctl is-active "$u" 2>&1)"
done

hdr "deliberately stopped?"
if [[ -e logs/STOP ]]; then
  row "STOP FILE SET" "$(cat logs/STOP 2>/dev/null || echo '(unreadable)')"
  echo "  -> that is why it is not running. Clear it: ./deploy/wsl/resume.sh"
else
  row "no stop file" "nothing holding it down"
fi

hdr "models loaded in ollama"
if command -v ollama >/dev/null 2>&1; then
  ollama ps 2>&1 | sed 's/^/  /'
else
  echo "  ollama is not on PATH"
fi

hdr "queue depth (asks gogig-detections)"
if [[ -x .venv/bin/python ]]; then
  # --status also preflights, so this doubles as "are both ends reachable".
  .venv/bin/python -m app.worker --status 2>&1 | sed 's/^/  /'
else
  echo "  no venv at $REPO/.venv"
fi

hdr "last 10 log lines"
# Tested separately, not piped into sed: a pipeline's exit status is the LAST
# command's, so `tail missing-file | sed ... || echo fallback` never fires the
# fallback and you get a silent blank instead of being told why.
if [[ -r logs/worker.log ]]; then
  tail -n 10 logs/worker.log | sed 's/^/  /'
else
  echo "  no logs/worker.log yet — the worker has not run from this directory"
fi
echo
