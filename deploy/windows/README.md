# Running the AI worker as a native Windows process

> **Not the path in use.** Ollama is installed in WSL on this laptop, so the
> worker runs there too — see [../wsl/README.md](../wsl/README.md). Keep this
> only if you ever want the worker as a Windows process talking to a Windows
> Ollama; it needs its own Python install, and `Stop-ScheduledTask` cannot stop
> it gracefully because Windows has no SIGTERM for Python to catch.


The worker polls gogig-detections for `awaiting_ai` tasks, runs them past a
local Ollama model, and posts the answers back. This sets it up to start on its
own when you log in.

**These scripts have not been run on Windows.** They were written and reviewed
on Linux, where PowerShell and Task Scheduler do not exist. Walk through
step 4 by hand once and read the output before trusting step 5.

---

## 1. Install Ollama and pull a model

Install from <https://ollama.com/download>, then:

```powershell
ollama pull qwen3-vl:30b
ollama list
```

> **On an RTX 4060 8GB**, `qwen3-vl:30b` does **not** fit in VRAM — it is a 30B
> MoE, roughly 17–18GB at Q4 — so Ollama offloads most of it to system RAM.
> It works, but expect minutes per image. `qwen3-vl:8b` fits properly and is
> several times faster; `qwen3-vl:2b` is faster still. Set whichever you pull as
> `OLLAMA_MODEL` and keep `OLLAMA_TIMEOUT_SECONDS` comfortably above your real
> worst case.

The installer adds Ollama to startup itself (tray icon → *Settings*), so you do
not need a scheduled task for it. `start-worker.ps1` waits for it and only
starts a server itself if nothing answers.

## 2. Get the repo and its dependencies

```powershell
cd $HOME
git clone <this repo> gogig-ai-detections
cd gogig-ai-detections
uv sync                  # or: python -m venv .venv; .venv\Scripts\pip install -e .
```

The scripts expect the venv at `.venv\Scripts\python.exe` inside the repo.

## 3. Configure `.env`

```powershell
Copy-Item .env.example .env
notepad .env
```

The worker needs only these — **no `DB_URL`, no `JWT_SECRET`**. It talks to
gogig-detections over HTTP and holds no database credential:

```ini
DETECTIONS_BASE_URL=https://detections.gogig.in
DETECTIONS_API_KEY=<gogig-detections' SERVICE_API_KEY>

OLLAMA_MODEL=qwen3-vl:30b
OLLAMA_TIMEOUT_SECONDS=900

# Slack alerts, same channel as the other services. Leave it blank for none.
UNHANDLED_SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...
```

> Leave a line **absent** rather than present-and-blank for anything you want
> the default of: `WORKER_NAME=` with nothing after it sets the name to the
> empty string instead of falling back to the hostname. (The code now guards
> that one specifically, but the rule holds for the rest.)

## 4. Check it by hand, before automating it

```powershell
# both ends reachable, model pulled, queue depth — runs nothing
.venv\Scripts\python -m app.worker --status

# one task, verbose, and post nothing back
.venv\Scripts\python -m app.worker --once --limit 1 --dry-run -v

# the launcher the scheduled task will use
.\deploy\windows\start-worker.ps1 -WorkerArgs '--once','-v'
```

Do the `--dry-run` one first on a real task and read the model's answer. It is
the only step that tells you the model is actually producing usable JSON on
this hardware, and it writes nothing while you find out.

## 5. Register it to start at logon

From an **elevated** PowerShell (Run as administrator), in the repo:

```powershell
.\deploy\windows\install-startup.ps1
Start-ScheduledTask -TaskName GogigAiWorker     # start it now, no reboot
```

Then watch it:

```powershell
Get-Content .\logs\worker.log -Wait -Tail 20
```

### Why logon and not boot

Ollama needs a logged-in user session to reach the GPU. A task running as
SYSTEM before anyone logs in can find no GPU and silently fall back to CPU, or
fail outright. So the task triggers **at logon** and runs inside your session.

If the laptop must come back on its own after a power cut or a Windows update
reboot, turn on auto-login (`netplwiz` → untick *Users must enter a user name
and password*) so a session exists for the task to run in. Do **not** switch the
task to *Run whether user is logged on or not* — that puts it back in session 0
with the same GPU problem.

Also worth setting, or the laptop will stop working overnight:

- **Power & sleep** → *Screen and sleep* → set sleep to **Never** when plugged in.
- **Power mode** → *Best performance*.
- Windows Update → *Active hours*, so a forced reboot does not land mid-batch.

## Day to day

| | |
|---|---|
| stop cleanly | `.\deploy\windows\stop-worker.ps1` (finishes the analysis in hand) |
| start again | `.\deploy\windows\resume-worker.ps1` |
| stop *now*, losing the current run | `Disable-ScheduledTask GogigAiWorker; Stop-ScheduledTask GogigAiWorker` |
| is it running? | `Get-ScheduledTask GogigAiWorker \| Get-ScheduledTaskInfo` |
| worker log | `logs\worker.log` (rotating, 10MB × 5) |
| launcher log | `logs\startup.log` — read this when the worker log is missing entirely |
| queue depth | `.venv\Scripts\python -m app.worker --status` |
| after a `git pull` | `uv sync`, then `stop-worker.ps1 -Wait` + `resume-worker.ps1` |
| remove it | `.\deploy\windows\uninstall-startup.ps1` |

### Stopping it

**The clean way — ask it to stop:**

```powershell
.\deploy\windows\stop-worker.ps1
.\deploy\windows\stop-worker.ps1 -Reason "freeing the GPU" -Wait
```

That writes `logs\STOP`. The worker finishes the analysis it is in the middle
of, **posts that result**, and exits — so no model run is thrown away. It takes
effect within a few seconds when idle, or after the current analysis when busy,
which can be minutes with a large model. `-Wait` blocks until it has actually
exited.

The worker also refuses to *start* while that file exists, so this survives a
reboot. Use it before a Windows update; resume afterwards:

```powershell
.\deploy\windows\resume-worker.ps1
```

which deletes the file, re-enables the task and starts it.

**The blunt way — kill it:**

```powershell
Disable-ScheduledTask -TaskName GogigAiWorker   # first, or it comes back
Stop-ScheduledTask    -TaskName GogigAiWorker
```

Disable first: the task is registered with `-RestartCount 999 -RestartInterval
2min`, so Task Scheduler treats a bare `Stop-ScheduledTask` as a failure and
relaunches it a couple of minutes later.

This is **not** graceful. `app/worker/loop.request_stop` only fires on a signal
Python can catch, and Windows has no SIGTERM — `Stop-ScheduledTask` calls
`TerminateProcess`, which does not run Python signal handlers. Stop it
mid-model-call and that call is lost.

The cost is the GPU time it had spent, nothing more: the result was never
posted, so the row is still `awaiting_ai` and the next poll redoes the task.
Nothing is corrupted and no answer is half-written. The same is true of a power
cut, which is why it is safe to pull the plug on this thing.

Running it in a console instead? **Ctrl-C** is graceful — SIGINT does reach the
handler.

### Is it running, and why not

```powershell
Get-ScheduledTask GogigAiWorker | Select-Object TaskName, State
Test-Path .\logs\STOP          # True = someone asked it to stop
Get-Content .\logs\STOP        # and why
```

`State` is `Running`, `Ready` (registered, waiting for the next logon or start)
or `Disabled`. A worker that is `Ready` but not working is usually either
stopped by that file or waiting on its poll interval.

### Ollama is separate

Stopping the worker does not stop Ollama, which keeps the model resident for
`OLLAMA_KEEP_ALIVE` and goes on holding that RAM. Quit it from its tray icon, or:

```powershell
Get-Process ollama, 'ollama app' -ErrorAction SilentlyContinue | Stop-Process
```

It comes back at your next logon from its own installer autostart, which none of
these scripts touch.

## Alerts

With `UNHANDLED_SLACK_WEBHOOK_URL` set, the worker posts to Slack when:

- **it will not start** — a bad `.env`, Ollama not running, the model not
  pulled, a rejected API key. Sent immediately, because the process is exiting
  and no second attempt is coming.
- **Ollama keeps failing** — down, out of memory, or everything timing out.
  After 3 in a row (`WORKER_ALERT_AFTER_FAILURES`), then at most hourly
  (`WORKER_ALERT_COOLDOWN_MINUTES`).
- **gogig-detections keeps failing** — unreachable, or rejecting results.
- **recovery**, once either of those starts working again — and only if the
  problem was announced, so the channel is never left thinking it is still down.

A single blip never alerts: a laptop on home wifi drops a poll now and then.
Nothing alerts when `ENV`/`ENVIRONMENT`/`DEPLOYMENT_ENV` is `local`, `dev`,
`development` or `test`, so testing is quiet.

## When it is not working

| symptom | where to look |
|---|---|
| no `logs\worker.log` at all | `logs\startup.log` — a missing venv or `.env` stops it before Python runs |
| task shows "Running" but nothing happens | `logs\worker.log`; then `--status` by hand in the same directory |
| `ollama_unreachable` | is the tray icon there? `curl http://127.0.0.1:11434/api/tags` |
| `model_not_pulled` | `ollama list` vs `OLLAMA_MODEL` in `.env` |
| `401`/`403` | `DETECTIONS_API_KEY` against gogig-detections' `SERVICE_API_KEY` |
| every row `ollama_timeout` | the model is too big for this box — raise `OLLAMA_TIMEOUT_SECONDS` or use a smaller one |
| rows stuck `awaiting_ai`, no errors | `Test-Path .\logs\STOP` — a leftover stop file; or the worker is not running, or `WORKER_WINDOW_DAYS` has aged the tasks out |
| task will not start at logon | Task Scheduler → *History* tab; and confirm the account it is registered under is the one logging in |

A task that failed its analysis is not in the log — it is on its row, with
`status='failed'`, `errorType` and `errorText`, visible in gogig-detections'
`/actions` and `/dashboard`. Look there for "why did this one task fail"; look
in the log for "why is nothing working".
