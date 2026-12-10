# Running the AI worker in WSL

Ollama and the worker both run inside the WSL distro, supervised by systemd.
One Windows scheduled task boots the distro at logon; everything else — restart
on crash, graceful stop, logging — is systemd's.

This is the path in use. `deploy/windows/` is the alternative where the worker
runs as a native Windows process; it exists, but WSL is better here: the
worker's Python is Linux Python (which is what the tests ran on), there is no
WSL↔Windows networking in the middle, and `SIGTERM` actually reaches the
worker's shutdown handler so `systemctl stop` finishes the analysis in hand
instead of killing it.

**The shell and PowerShell here have not been run on Windows/WSL.** The systemd
units are verified (`systemd-analyze verify`, clean) and the shell parses, but
nothing has been executed on the real machine. Step 4 is where you find out.

---

## 1. Check the two things that silently ruin this

```bash
# in WSL
nvidia-smi                 # must list the RTX 4060
cat /proc/version          # must say microsoft (WSL)
ps -p 1 -o comm=           # want "systemd"; see step 3 if not
```

```powershell
# in PowerShell
wsl -l -v                  # VERSION must be 2 — WSL1 has no GPU passthrough
```

If `nvidia-smi` does not work: install the **Windows** NVIDIA driver. Never
install a driver inside WSL — that breaks the passthrough.

### Where the models live matters

You mentioned the D drive. Two very different cases:

```bash
echo "$OLLAMA_MODELS"
mount | grep -E ' / | /mnt/d '
du -sh ~/.ollama/models 2>/dev/null
```

- Models on the distro's own ext4 (`~/.ollama/models`, even if the distro's
  `.vhdx` lives on D:) — fine, native speed.
- Models on a Windows path (`/mnt/d/...`) — that is the **9p filesystem and it
  is slow**. A 17GB model reload across it can take many minutes, every time
  it is evicted. `OLLAMA_KEEP_ALIVE=30m` hides it while the worker is busy and
  stops hiding it the moment the worker idles past the keep-alive.

If the models are on `/mnt/d`, move them onto the distro before automating
anything. To keep them physically on D:, move the whole distro instead:

```powershell
wsl --shutdown
wsl --export Ubuntu D:\wsl\ubuntu.tar
wsl --unregister Ubuntu
wsl --import Ubuntu D:\wsl\ubuntu D:\wsl\ubuntu.tar --version 2
```

## 2. The repo, in WSL

```bash
cd ~
git clone <gogig-ai-detections> gogig-ai-detections
cd gogig-ai-detections
uv sync                 # or: python3 -m venv .venv && .venv/bin/pip install -e .
cp .env.example .env
nano .env
```

Only two values are required — **no `DB_URL`, no `JWT_SECRET`**; the worker
holds no database credential:

```ini
DETECTIONS_BASE_URL=https://detections.gogig.in
DETECTIONS_API_KEY=<gogig-detections' SERVICE_API_KEY>
OLLAMA_MODEL=qwen3-vl:30b
UNHANDLED_SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...
```

> Delete a line rather than leaving it blank for anything you want the default
> of. `WORKER_NAME=` with nothing after it sets the name to empty rather than
> falling back to the hostname.

Keep the repo inside the distro (`~/...`), not on `/mnt/d` — same 9p problem,
and the worker writes its log on every task.

## 3. systemd

```bash
ps -p 1 -o comm=
```

Not `systemd`? Add it and restart the distro **from Windows** (closing the
terminal is not enough):

```bash
sudo tee -a /etc/wsl.conf <<'EOF'
[boot]
systemd=true
EOF
```

```powershell
wsl --shutdown
```

`install.sh` does this for you and tells you to shut down, if you skip it.

## 4. Prove it works by hand, before automating

```bash
.venv/bin/python -m app.worker --status                      # both ends + queue depth
.venv/bin/python -m app.worker --once --limit 1 --dry-run -v # one real task, writes nothing
```

The `--dry-run` is the one that matters: it is the only step that tells you the
model produces usable JSON **on this hardware**, and it writes nothing while you
find out. Read the answer it prints, and the `model answered in …ms` line — that
number is your real throughput.

## 5. Install the services

```bash
sudo ./deploy/wsl/install.sh
```

It checks systemd, the venv, the `.env` keys and the GPU, installs
`ollama.service` only if Ollama's own installer did not already, installs
`gogig-ai-worker.service`, clears a leftover stop file, and starts both.

```bash
systemctl status gogig-ai-worker
journalctl -u gogig-ai-worker -f
```

## 6. Boot the distro at logon

From an **elevated** PowerShell, in the repo (via `\\wsl$\...` or a Windows
clone of just `deploy/`):

```powershell
.\deploy\wsl\install-startup.ps1
Start-ScheduledTask -TaskName GogigWslWorker
Get-Content "$env:LOCALAPPDATA\gogig-ai-worker\boot.log" -Tail 10
```

That task runs `wsl -d <distro> -- /bin/true`, which is enough to boot the
distro; systemd then starts both services, and the distro stays up because
systemd stays up. The log line records whether each service came up, so
`boot.log` answers "did it start?" without going into WSL.

Then, so it survives an unattended restart:

- **Auto-login** (`netplwiz`, untick *Users must enter a user name and
  password*) — the task triggers at logon, because the GPU path is reliable in
  a real session and is the thing that silently degrades to CPU without one.
- **Sleep → Never** when plugged in, Power mode → Best performance.
- Windows Update → set active hours, so a forced reboot does not land mid-batch.

Reboot and confirm it comes back.

## 7. Check on it remotely (optional)

Everything above assumes you are at the keyboard. To run the same `systemctl`/
`journalctl` commands from anywhere — without a port-forward, a static IP, or
driving to wherever this laptop lives — put it on a [Tailscale](https://tailscale.com)
tailnet:

```bash
./deploy/wsl/setup-tailscale.sh <authkey>
```

Get an auth key from <https://login.tailscale.com/admin/settings/keys> first
(reusable, not ephemeral). See the script's own header comment for what it
does and why (TUN/systemd preflight, Tailscale SSH instead of OpenSSH,
`--accept-dns=false` and why). Once it's up, any other device on the same
tailnet can run:

```bash
tailscale ssh you@<this-machine's-tailscale-name>
./deploy/wsl/status.sh          # or journalctl -u gogig-ai-worker -f
```

No password, no key file to manage — it authenticates as your Tailscale
identity, and access is controlled from the admin console's ACLs, not from
anything on this box.

## Double-click shortcuts (`deploy/wsl/bat/`)

Windows `.bat` wrappers, so the day-to-day actions do not need a terminal.
Copy the folder somewhere handy (Desktop, or pin them to the taskbar) — they
reach into WSL by absolute path and do not care where they live.

| file | what it does |
|---|---|
| `worker-status.bat` | enabled? running? stop file? models loaded? queue depth? last 10 log lines |
| `worker-logs.bat` | follows `logs/worker.log`; Ctrl-C stops *watching*, not the worker |
| `worker-stop.bat` | stops it cleanly — a reboot starts it again |
| `worker-stop-until-resumed.bat` | also keeps it down over reboots, with a note saying who and when |
| `worker-resume.bat` | clears the stop file and starts it |

**Edit `_config.bat` first** if your setup differs from the defaults:

```bat
set "DISTRO="                        rem empty = your default distro
set "REPO=~/gogig-ai-detections"     rem the path INSIDE WSL
```

`DISTRO` is not auto-detected on purpose: `wsl -l -q` outputs UTF-16LE, which
`cmd`'s `for /f` reads as garbage with embedded nulls — a reliable way to end up
with a distro name that looks right and matches nothing. Leave it empty and WSL
uses your default, or type the name.

Each one ends with `pause` so a double-clicked window stays open for you to read.

### The sudo prompt

`worker-stop.bat` and `worker-resume.bat` run `sudo systemctl` inside WSL, so
they will ask for your WSL password. That works — the window is interactive —
but to skip it:

```bash
sudo ./deploy/wsl/allow-sudoless-control.sh
```

That installs `/etc/sudoers.d/gogig-ai-worker` allowing exactly
`systemctl start|stop|restart gogig-ai-worker.service` without a password, and
nothing else. It validates the rule with `visudo -c` before installing it,
because a malformed sudoers file locks you out of `sudo` entirely — including
the `sudo` you would need to repair it. Undo with
`sudo rm /etc/sudoers.d/gogig-ai-worker`.

`worker-status.bat` and `worker-logs.bat` never need sudo.

## Day to day

| | |
|---|---|
| stop it | `./deploy/wsl/stop.sh` — waits for the analysis in hand; **a reboot starts it again** |
| stop it over a reboot | `./deploy/wsl/stop.sh --keep-stopped` — stays down until you resume |
| resume | `./deploy/wsl/resume.sh` · or `sudo systemctl start gogig-ai-worker` |
| is it running | `systemctl is-active gogig-ai-worker` |
| why isn't it | `journalctl -u gogig-ai-worker -n 50 --no-pager`; `cat logs/STOP` |
| logs | `journalctl -u gogig-ai-worker -f` · `tail -f logs/worker.log` |
| queue depth | `.venv/bin/python -m app.worker --status` |
| check on it from elsewhere | `./deploy/wsl/setup-tailscale.sh <authkey>` once, then `tailscale ssh you@<name>` from anywhere |
| after a `git pull` | `uv sync && ./deploy/wsl/stop.sh && sudo systemctl start gogig-ai-worker` |
| remove | `sudo ./deploy/wsl/uninstall.sh` |

### Two kinds of stop

**`./deploy/wsl/stop.sh`** — the normal one. Sends SIGTERM, which reaches the
worker's shutdown handler, so it finishes the analysis in hand, posts that
result, and exits. The service stays `enabled`, so **a reboot starts it again**,
and `sudo systemctl start gogig-ai-worker` starts it sooner. Use this for
"stop for now".

**`./deploy/wsl/stop.sh --keep-stopped`** — also writes `logs/STOP`, which stops
the worker *starting* as well. That is the only way to stay down across a
restart while the unit is still enabled, since systemd would otherwise bring it
straight back the moment the distro boots. Needs `resume.sh` to undo. Use this
before a Windows update, or when you want the GPU for something else for a while.

Either way nothing is lost: a task that was not reached, or whose result was
never posted, is still `awaiting_ai` and comes back on the next poll. The same
is true of a power cut, so it is safe to pull the plug on this machine.

`Restart=on-failure`, not `always`: a clean exit is deliberate, and
`Restart=always` would relaunch the worker every 30 seconds against a stop file
that is doing its job.

## When it is not working

| symptom | where to look |
|---|---|
| nothing started after a reboot | `$env:LOCALAPPDATA\gogig-ai-worker\boot.log` on Windows |
| `ps -p 1` is not systemd | `/etc/wsl.conf`, then `wsl --shutdown` from Windows |
| service won't start | `journalctl -u gogig-ai-worker -n 50 --no-pager` |
| it exits straight away, exit 0 | a stop file: `cat logs/STOP`, then `resume.sh` |
| `ollama_unreachable` | `systemctl status ollama`; `curl 127.0.0.1:11434/api/tags` |
| `model_not_pulled` | `ollama list` vs `OLLAMA_MODEL` in `.env` |
| `401`/`403` | `DETECTIONS_API_KEY` vs gogig-detections' `SERVICE_API_KEY` |
| everything `ollama_timeout` | model too big for this box, or the weights are on `/mnt/d` |
| horribly slow but working | `nvidia-smi` during a run — if the GPU is idle it is on CPU |
| rows stuck `awaiting_ai` | the worker is down, a stop file is set, or `WORKER_WINDOW_DAYS` aged them out |

A task that *failed its analysis* is not in these logs — it is on its row, with
`status='failed'`, `errorType` and `errorText`, in gogig-detections' `/actions`
and `/dashboard`. Look there for "why did this one task fail"; look here for
"why is nothing happening".
