#!/usr/bin/env bash
# Installs the worker (and Ollama, if it has no unit) as systemd services
# inside WSL, so they come up whenever the distro boots.
#
#   sudo ./deploy/wsl/install.sh
#
# Checks first, because every one of these is a silent failure otherwise:
# systemd actually being PID 1, the venv, the .env, and the GPU.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# The user the services run as: whoever invoked sudo, not root. The worker
# writes logs/ inside the repo, and root-owned logs are a nuisance afterwards.
RUN_USER="${SUDO_USER:-$USER}"
UNIT_DIR=/etc/systemd/system
WORKER_UNIT=gogig-ai-worker.service

say()  { printf '  %s\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '\n  \033[31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

echo
echo "Installing the gOGig AI worker into WSL systemd"
say "repo: $REPO"
say "user: $RUN_USER"
echo

[[ $EUID -eq 0 ]] || die "Run with sudo: sudo ./deploy/wsl/install.sh"

grep -qi microsoft /proc/version || warn "This does not look like WSL. Continuing anyway."

# ---- systemd has to be PID 1 ------------------------------------------------
# WSL does not run systemd unless /etc/wsl.conf asks for it, and the change
# needs a full `wsl --shutdown` from Windows -- not just closing the terminal.
if [[ "$(ps -p 1 -o comm= 2>/dev/null)" != "systemd" ]]; then
  if ! grep -qs '^\s*systemd\s*=\s*true' /etc/wsl.conf; then
    printf '[boot]\nsystemd=true\n' >> /etc/wsl.conf
    ok "added systemd=true to /etc/wsl.conf"
  fi
  die "systemd is not running yet. From Windows PowerShell:

      wsl --shutdown

  then reopen WSL and run this script again."
fi
ok "systemd is PID 1"

# ---- the things the worker needs -------------------------------------------
[[ -x "$REPO/.venv/bin/python" ]] || die "No venv at $REPO/.venv — run: uv sync"
ok "venv found"

[[ -f "$REPO/.env" ]] || die "No .env at $REPO/.env — copy .env.example and set DETECTIONS_BASE_URL and DETECTIONS_API_KEY"
for key in DETECTIONS_BASE_URL DETECTIONS_API_KEY; do
  value="$(grep -E "^${key}=" "$REPO/.env" | tail -1 | cut -d= -f2- | tr -d '"'"'"' ' || true)"
  [[ -n "$value" ]] || die "$key is empty in $REPO/.env"
done
ok ".env has DETECTIONS_BASE_URL and DETECTIONS_API_KEY"

# ---- the GPU ----------------------------------------------------------------
# Not fatal: it will run on CPU, just far too slowly to be useful. Worth saying
# loudly now rather than discovering it from the timings a week later.
if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
  ok "GPU visible: $(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -1)"
else
  warn "nvidia-smi does not work here — the model will run on CPU."
  warn "Needs WSL2 plus the WINDOWS NVIDIA driver (never a driver inside WSL)."
fi

# ---- ollama -----------------------------------------------------------------
if systemctl list-unit-files ollama.service >/dev/null 2>&1 && \
   [[ -f "$UNIT_DIR/ollama.service" || -f /lib/systemd/system/ollama.service ]]; then
  ok "ollama.service already exists (from Ollama's own installer) — leaving it alone"
else
  OLLAMA_BIN="$(command -v ollama || true)"
  [[ -n "$OLLAMA_BIN" ]] || die "ollama is not on PATH. Install it: curl -fsSL https://ollama.com/install.sh | sh"
  sed -e "s|__USER__|$RUN_USER|g" -e "s|__OLLAMA__|$OLLAMA_BIN|g" \
      "$REPO/deploy/wsl/ollama.service" > "$UNIT_DIR/ollama.service"
  ok "installed ollama.service ($OLLAMA_BIN)"
fi

# ---- the worker -------------------------------------------------------------
sed -e "s|__USER__|$RUN_USER|g" -e "s|__REPO__|$REPO|g" \
    "$REPO/deploy/wsl/$WORKER_UNIT" > "$UNIT_DIR/$WORKER_UNIT"
ok "installed $WORKER_UNIT"

# A stop file left from last time would make the worker exit 0 immediately and,
# with Restart=on-failure, never come back -- looking like a broken install.
if [[ -e "$REPO/logs/STOP" ]]; then
  warn "removing a leftover stop file: $REPO/logs/STOP"
  rm -rf "$REPO/logs/STOP"
fi

systemctl daemon-reload
systemctl enable --now ollama.service
# Give ollama a moment so the worker's preflight does not fail on a cold start
# and burn a restart delay for no reason.
for _ in $(seq 1 30); do
  curl -sf --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break
  sleep 1
done
systemctl enable --now "$WORKER_UNIT"

echo
ok "Installed and started."
echo
say "status:   systemctl status $WORKER_UNIT"
say "logs:     journalctl -u $WORKER_UNIT -f"
say "          tail -f $REPO/logs/worker.log"
say "stop:     $REPO/deploy/wsl/stop.sh      (finishes the analysis in hand)"
say "resume:   $REPO/deploy/wsl/resume.sh"
echo
say "Last step, on the WINDOWS side, so the distro boots at logon:"
say "  deploy/wsl/install-startup.ps1   (from an elevated PowerShell)"
echo
