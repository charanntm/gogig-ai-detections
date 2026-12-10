#!/usr/bin/env bash
# Lets you start/stop/restart the worker without typing a sudo password.
#
#   sudo ./deploy/wsl/allow-sudoless-control.sh
#
# Why: stop.sh and resume.sh call `sudo systemctl`, which prompts. That is fine
# in a terminal and annoying from a double-clicked .bat. This adds a sudoers
# rule scoped to EXACTLY those three systemctl commands on this one unit --
# not blanket NOPASSWD, which would hand over the whole machine.
set -euo pipefail

UNIT=gogig-ai-worker.service
DROPIN=/etc/sudoers.d/gogig-ai-worker
RUN_USER="${SUDO_USER:-$USER}"
SYSTEMCTL="$(command -v systemctl)"

[[ $EUID -eq 0 ]] || { echo "Run with sudo: sudo $0" >&2; exit 1; }
[[ -n "$SYSTEMCTL" ]] || { echo "systemctl not found" >&2; exit 1; }

# Written to a temp file and validated before it goes live: a malformed
# sudoers file locks everyone out of sudo entirely, including the sudo you
# would need to fix it.
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
cat > "$TMP" <<EOF
# Added by deploy/wsl/allow-sudoless-control.sh
# Scoped to three commands on one unit. Nothing else is password-free.
$RUN_USER ALL=(root) NOPASSWD: $SYSTEMCTL start $UNIT, $SYSTEMCTL stop $UNIT, $SYSTEMCTL restart $UNIT
EOF

if ! visudo -c -q -f "$TMP"; then
  echo "The generated rule is not valid sudoers syntax - not installing it." >&2
  cat "$TMP" >&2
  exit 1
fi

install -m 0440 -o root -g root "$TMP" "$DROPIN"
echo "Installed $DROPIN for user '$RUN_USER':"
sed 's/^/  /' "$DROPIN"
echo
echo "Check it took effect (should print the three commands, no password prompt):"
echo "  sudo -l -U $RUN_USER | grep -i gogig"
echo
echo "Remove it with: sudo rm $DROPIN"
