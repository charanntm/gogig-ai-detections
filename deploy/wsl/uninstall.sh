#!/usr/bin/env bash
# Removes the worker service. Leaves Ollama alone -- it is useful on its own and
# may have come from its own installer.
set -euo pipefail

UNIT=gogig-ai-worker.service
[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }

# Stop first, and gracefully: SIGTERM lets it finish the analysis in hand
# rather than abandoning a model run whose row would stay awaiting_ai.
systemctl stop "$UNIT" 2>/dev/null || true
systemctl disable "$UNIT" 2>/dev/null || true
rm -f "/etc/systemd/system/$UNIT"
systemctl daemon-reload
echo "Removed $UNIT."
echo "Ollama left running. To remove it too: sudo systemctl disable --now ollama.service"
