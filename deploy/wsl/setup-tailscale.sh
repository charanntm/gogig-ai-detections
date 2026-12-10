#!/usr/bin/env bash
# Puts this WSL distro on a tailnet with Tailscale SSH turned on, so the
# worker/Ollama box can be checked on (status, live logs) from anywhere,
# without a port-forward, a static IP, or going near the laptop itself --
# the same reason the worker already polls OUT to gogig-detections instead of
# needing an inbound connection (see README.md's "laptop behind NAT").
#
#   ./deploy/wsl/setup-tailscale.sh <authkey>      non-interactive (recommended)
#   TS_AUTHKEY=<authkey> ./deploy/wsl/setup-tailscale.sh
#   ./deploy/wsl/setup-tailscale.sh                interactive browser login instead
#
# Get an auth key: https://login.tailscale.com/admin/settings/keys -> Generate
# auth key. Reusable, NOT ephemeral (ephemeral nodes remove themselves when
# they disconnect, which defeats the point of a box meant to stay reachable),
# and set an expiry you're comfortable with (90 days is Tailscale's default).
#
# Tailscale SSH, not OpenSSH: no sshd config, no authorized_keys to manage, no
# port 22 exposed to anything but the tailnet -- access is whoever your
# tailnet's ACLs allow, which defaults to "everyone in your account" and is
# tightened from the admin console, not from this box.
#
# --accept-dns=false on purpose: this box already resolves DETECTIONS_BASE_URL
# and talks to Ollama on 127.0.0.1 just fine today. Accepting the tailnet's
# MagicDNS would rewrite /etc/resolv.conf, which WSL2 already manages
# dynamically itself (see README.md's "where the models live" section on WSL
# quirks) -- one more thing rewriting that file is a new way for DNS to break
# for no benefit this box needs.
set -euo pipefail

AUTHKEY="${1:-${TS_AUTHKEY:-}}"

echo "== 1. TUN device (Tailscale needs it; WSL2 has it by default) =="
if [[ -e /dev/net/tun ]]; then
  echo "  /dev/net/tun present"
else
  echo "  MISSING: /dev/net/tun" >&2
  echo "  Add to /etc/wsl.conf on the Windows side:" >&2
  echo '    [boot]' >&2
  echo '    systemd=true' >&2
  echo "  then from PowerShell: wsl --shutdown, and reopen the distro." >&2
  exit 1
fi

echo
echo "== 2. systemd (needed for tailscaled as a service, same as the worker's own unit) =="
if [[ "$(ps -p 1 -o comm=)" == "systemd" ]]; then
  echo "  systemd is PID 1"
else
  echo "  PID 1 is not systemd -- see deploy/wsl/README.md step 1 ('Not systemd?')." >&2
  exit 1
fi

echo
echo "== 3. Install Tailscale =="
if command -v tailscale >/dev/null 2>&1; then
  echo "  already installed: $(tailscale version | head -n1)"
else
  curl -fsSL https://tailscale.com/install.sh | sh
fi

sudo systemctl enable --now tailscaled
echo "  tailscaled: $(systemctl is-active tailscaled)"

echo
echo "== 4. Bring it up, with Tailscale SSH on =="
if [[ -n "$AUTHKEY" ]]; then
  sudo tailscale up --ssh --accept-dns=false --authkey="$AUTHKEY"
else
  echo "  No auth key given -- this prints a login URL."
  echo "  Open it on the Windows side (or anywhere already signed into your tailnet)."
  sudo tailscale up --ssh --accept-dns=false
fi

echo
echo "== 5. Status =="
tailscale status
HOSTNAME_TS="$(tailscale status --self --json 2>/dev/null | grep -o '"DNSName":"[^"]*"' | head -n1 | cut -d'"' -f4 | sed 's/\.$//')"
IP_TS="$(tailscale ip -4)"

echo
echo "Reachable from any other device on this tailnet as:"
echo "  ${HOSTNAME_TS:-<see DNSName above>}  (or $IP_TS)"
echo
echo "From the OTHER end (no password, no key file -- authenticates as your"
echo "Tailscale identity), either of:"
echo "  tailscale ssh $USER@${HOSTNAME_TS:-$IP_TS}"
echo "  ssh $USER@${HOSTNAME_TS:-$IP_TS}            # once Tailscale SSH is up, works too"
echo
echo "Once connected, everything deploy/wsl/README.md's cheat-sheet already"
echo "covers works exactly the same remotely:"
echo "  cd ~/gogig-ai-detections && ./deploy/wsl/status.sh   # one-shot status + last logs"
echo "  journalctl -u gogig-ai-worker -f                     # live logs"
echo "  journalctl -u ollama -f                              # Ollama's own log"
