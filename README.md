<p align="center">
  <img src="gogig-logo.png" alt="gOGig" width="360" />
</p>

<h1 align="center">gOGig AI Detections</h1>

<p align="center">
  A FastAPI service that sends a task's photos and a prompt to Claude for
  analysis, and writes the result back into the platform's TaskActionResults
  table.
</p>

---

## What is gogig-ai-detections?

`gogig-ai-detections` is a small Python/FastAPI service meant to run on a box with
[Claude Code](https://claude.com/claude-code) installed. It exposes one job:
given a `taskId`, a free-form prompt, and some image URLs, ask Claude to look
at the images and answer the prompt — then save that answer where the rest of
the gOGig platform already looks for detection results.

Every result is treated as one more **action**, the same model `gogig-detections`
uses: the outcome lands in `TaskActionResults` under the action `ai_analysis`,
so anything already reading that table (reports, dashboards, review tools) can
pick it up without knowing this service exists.

## The pull worker (`app/worker`)

**This is the current path.** The `POST /analyze` service below is the original
one, kept for reference — it needs a box that gogig-detections can open a
connection to, and the box running the model is now a laptop behind NAT. So the
flow is inverted: gogig-detections' `ai_analysis` action marks each task's
`TaskActionResults` row `awaiting_ai`, and this worker pulls the work.

```
          gogig-detections (ECS)                    this laptop
          ──────────────────────                    ───────────
  ai_analysis sets status='awaiting_ai'
                                        GET  /ai-analysis/tasks   ◀── poll
            prompt + image URLs ───────▶
                                                     fetch images, run ollama
                                        POST /ai-analysis/results ───▶
  parses, evaluates flags, writes the
  row, raises TaskValidationReasons
```

The worker holds **no database credentials and no copy of the prompts**. The
prompt and the image URLs arrive with the work, and gogig-detections does all
the interpretation, so nothing here can drift from the prompts it is answering.

```bash
python -m app.worker              # poll until stopped
python -m app.worker --status     # preflight + queue depth, run nothing
python -m app.worker --once       # one poll, then exit (cron, or a smoke test)
python -m app.worker --dry-run    # run the model, post nothing back
python -m app.worker --limit 1 -v # one task, verbose
```

Config is `DETECTIONS_BASE_URL` + `DETECTIONS_API_KEY` and the `OLLAMA_*` /
`WORKER_*` vars — see `.env.example`. `app/worker/settings.py` is a separate
settings class from `app/core/settings.py` on purpose: that one requires
`DB_URL` and `JWT_SECRET` because it configures the FastAPI service, and asking
the laptop for a database credential it must not have would be wrong.

One module per concern:

| file | what it does |
|---|---|
| `settings.py` | env config, validated at startup |
| `detections_api.py` | the two HTTP calls, and the payload dataclasses |
| `images.py` | fetch an image URL, base64 it for the model |
| `ollama_runner.py` | one prompt + images → one answer, via `/api/chat` |
| `runner.py` | one task: run its calls, post its answers |
| `loop.py` | poll, back off when idle, stop cleanly (signal or stop file) |
| `logging_setup.py` | console + rotating log file |
| `__main__.py` | the CLI and the preflight |

### Running it on the Windows laptop

Ollama runs in WSL on that laptop, so the worker does too, supervised by
systemd — `deploy/wsl/`, see [deploy/wsl/README.md](deploy/wsl/README.md). One
Windows scheduled task boots the distro at logon; systemd does the rest. That
also means `SIGTERM` reaches the shutdown handler, so `systemctl stop` finishes
the analysis in hand rather than killing it.

`deploy/windows/` is the native-Windows alternative, kept but not in use. The
units are verified and the shell parses, but none of it has been run on the real
machine yet.

### Running out of VRAM

An 8GB card is the binding constraint, and three images in one call is what
pushes it over. Three things work together:

- **`WORKER_IMAGE_MAX_EDGE` (1024)** — `images.py` shrinks every photo before
  the model sees it. A 4032×3024 phone photo becomes 1024×768: **16× fewer
  pixels**, 5.8MB → 53KB, and the vision encoder allocates per patch. This is
  the change that actually moves the ceiling. Pillow is a base dependency; if
  it is missing, images go full-size with one warning rather than failing.
- **`ollama_out_of_memory`** — Ollama reports an OOM as a plain HTTP 500 with
  the allocator's message in the body, so `ollama_runner` matches on that text
  and gives it its own `errorType`. A row then reads as a capacity problem, not
  a bug, and the message names the three levers.
- **`WORKER_OOM_RETRY`** — on an OOM the worker halves the images and tries
  again (3 → 1, 4 → 2 → 1) instead of failing the row. A degraded answer posts
  `usedImageUrls`, and the row records `analysedImageCount` /
  `plannedImageCount` — so it never claims to have judged photos the model
  never saw. The alert still fires: a box that keeps running out of memory is
  worth knowing about even when the retry papers over it.

Beyond that: a smaller model (`qwen3-vl:4b` leaves real headroom on 8GB),
`maxUntypedImages` on the gig's propertyName, and
`OLLAMA_MAX_LOADED_MODELS=1` / `OLLAMA_NUM_PARALLEL=1` so Ollama does not hold
two models resident.

### Stopping it cleanly

`WORKER_STOP_FILE` (default `logs/STOP`) is checked between polls and between
tasks — never during a model call. Create it and the worker finishes the
analysis in hand, posts that result, and exits; it then refuses to start until
the file is gone, so a stop survives a reboot. It is **opt-in**: under systemd a
plain `systemctl stop` (what `deploy/wsl/stop.sh` does) is enough, and the file
is only for staying down across a restart (`stop.sh --keep-stopped`). Checked before preflight, so a
deliberately stopped worker does not alert about the Ollama it was told to leave
alone, and it exits 0 so Task Scheduler does not treat it as a crash to restart.
This exists because Windows has no SIGTERM: `request_stop` only fires on Ctrl-C,
and `Stop-ScheduledTask` calls `TerminateProcess`, losing the call in flight.

### Alerts

With `UNHANDLED_SLACK_WEBHOOK_URL` set (the same var gogig-detections and this
service use, so all three land in one channel), `app/worker/alerting.py` posts
when the worker will not start, when Ollama keeps failing, when
gogig-detections keeps failing, and when either recovers. A problem alerts only
after `WORKER_ALERT_AFTER_FAILURES` in a row (default 3) and then at most once
per `WORKER_ALERT_COOLDOWN_MINUTES` (default 60), so a flaky poll is quiet and
a weekend outage is a handful of messages rather than thousands. A recovery is
announced only if the problem was. It does not reuse
`app/services/slack_alert.py`, which imports `app.core.settings` and so would
drag `DB_URL` onto the laptop.

### Logs

Everything goes to the console **and** to a rotating file — the worker runs
unattended with no CloudWatch behind it, so an overnight failure has to
survive the terminal being closed.

```
WORKER_LOG_FILE=logs/worker.log   # empty, or --log-file -, for console only
WORKER_LOG_LEVEL=INFO             # -v overrides to DEBUG
WORKER_LOG_MAX_BYTES=10485760     # 10MB per file
WORKER_LOG_BACKUP_COUNT=5         # 5 backups + the active file = 60MB worst case
```

Rotation is by **size, not time** — there is no retention period in days.
`worker.log` is rolled to `worker.log.1` when it passes `WORKER_LOG_MAX_BYTES`,
the older ones shift down, and `worker.log.5` is dropped. A task-analysis costs
about 535 bytes at INFO, so 60MB holds roughly 115,000 of them: at what one
laptop can physically get through (~450/day, two images a task at a minute and
a half each) that is months of history, and the oldest lines are dropped on
volume rather than on a date. Swap `RotatingFileHandler` for
`TimedRotatingFileHandler` in `logging_setup.py` if you need "keep N days"
instead.

`logs/` is gitignored. The path is relative to where the worker was started,
which has to be the repo root for `python -m app.worker` to resolve the
package. The first line of every run names the file it is writing to, so a log
someone hands you says where it came from. Rotating rather than
append-forever: at DEBUG the model's own answers are logged, and a worker left
running for weeks would otherwise fill the disk the weights need.

The file is opened as UTF-8 explicitly. The prompts carry em-dashes and a Hindi
reference, and on Windows the default encoding (cp1252) would raise
`UnicodeEncodeError` partway through a log line.

Things worth knowing:

- **A propertyName's calls are posted in one request.** gogig-detections clears
  the previous run's flags once per request and decides `manualProcess` from
  every photo under the propertyName, so posting them one at a time would let a
  clean photo un-flag an issue a sibling photo just raised.
- **Sequential, not concurrent.** The model is one local process with one GPU
  behind it; running two analyses at once makes both slower rather than
  finishing sooner. No thread pool, unlike the service's
  `app/services/concurrency.py`.
- **Nothing is claimed.** A row stays `awaiting_ai` until its result is
  written, so a failed post just means the work comes back on a later poll —
  and two workers would both pick up the same tasks. Add a claim/lease before
  running a second one.
- **`keep_alive` keeps the model resident** between calls (default `30m`).
  Reloading ~17GB of weights per call would cost far more than the inference.
- **`OLLAMA_TIMEOUT_SECONDS` defaults to 900.** `qwen3-vl:30b` is a 30B MoE
  that does not fit an 8GB card, so most of it is offloaded to system RAM and
  one image can take minutes. A short timeout just turns slow answers into
  `failed` rows; if throughput matters more than model size, a model that fits
  VRAM is the bigger win.
- **Preflight runs before the first task** — Ollama reachable, model pulled,
  gogig-detections reachable and the key accepted. A wrong value would
  otherwise surface as every row failing one at a time.

---

## How it works

```
POST /analyze { taskId, prompt, imageUrls? }
        │
        ├─ 0. authenticate (see Auth below) — 401/403 if it fails
        ├─ 1. look up the task (404 if it doesn't exist)
        ├─ 2. return 202 immediately
        │
        └─ 3. in the background:
               a. download each image URL to a temp folder
               b. run `claude -p "<prompt + image paths>" --output-format json`
               c. write ONE row to TaskActionResults:
                    success   → propertyResult = "analysed", resultMetadata = the answer
                    no_result → Claude ran but gave back nothing usable
                    failed    → download error, timeout, or Claude itself errored
```

The request never waits for Claude — it's a fire-and-forget call. There's no
`pending`/`running` placeholder row either; the first (and only) row written
for a task is already the final outcome.

### Several photos, one call

When a task has several photos of different `itemType`s that one `propertyName`
should cover (e.g. a shop's glow sign, painting, and sunboard), there are two
ways to analyse them, both going through the same `itemTypes` field
(`AnalyzeRequest.itemTypes` in `app/schemas.py`):

- **Split** — the caller sends one `/analyze` call per photo, each with
  `itemTypes` holding that one `itemType`. Each call gets its own Claude
  answer, and the answers accumulate into `resultMetadata.responses[itemType]`
  on the same row rather than overwriting each other.
- **Combined** — the caller sends ONE `/analyze` call with every photo's URL
  in `imageUrls` and every matching `itemType` in `itemTypes` (same order).
  Claude reads all of them together in a single prompt and gives back ONE
  combined answer, written as `resultMetadata.response` with an `itemTypes`
  array alongside `imageUrls` so a reviewer can tell which photo is which.

This service only reacts to what it's sent — it never decides which mode to
use. On the gogig-detections side, that choice comes from `GigDetails.
propertyNameConfig` itself (or a jobType's `default_config` fallback —
see `ai_analysis_jobs.py`'s `resolve_property_config`). A propertyName's
entry is either the legacy flat list of item_types (split, unchanged
default) or `{"itemTypes": [...], "combinedCall": true}` to switch that
propertyName to combined:

```json
{
  "wallPaintingAnalysis": ["glow_board"],
  "findLeads": {"itemTypes": ["acp_board", "shutter_board"], "combinedCall": true}
}
```

### Re-running a task

`POST /analyze` for a task that already has an `ai_analysis` result is a
re-run, and it starts clean. Before Claude is invoked, the job clears
everything the previous run of that `propertyName` flagged on the task:

- the `TaskValidationReason` rows for every code that property's evaluator can
  raise (`brandComplianceIssue`, `roadVisibilityIssue`, `obstructionPresent`,
  `paintingQualityIssue` for `wallPaintingAnalysis`), sent to gogig-api-nestjs
  as `clearReasons` so it also recomputes `Tasks.isAnswerValid` / `isWarned` /
  `taskValidation` from whatever reasons remain;
- `TaskActionResults.manualProcess` on that property's row, back to `0`.

The fresh result then raises only its own flags. A re-run that comes back clean
leaves the task un-flagged; one that still finds issues re-flags it. Property
names without a flag evaluator (e.g. `findLeads`) never had flags, so nothing
is touched for them. A task that carries no flags makes no backend call.

For a bundled `propertyName` (several item types on one row), the clear is
per task, not per item type, since a bundle always re-runs all its pieces
together. Each piece then computes `manualProcess` from every piece's answer
on the shared row, so the row is un-flagged only once all of them are clean.

### Attempts and last-run time

Every terminal write to a task's `ai_analysis` row (success, failure, or
no-result) bumps `TaskActionResults.attempts` and sets `lastRunAt`, same
columns gogig-detections' own ops dashboards already read for every other
action. The increment is capped at this action's `Actions.maxAttempts` — read
fresh from the database on each write, not hardcoded — so raising that column
for `ai_analysis` (seeded at `1`, see `docs/ai-analysis-action.sql`) is all it
takes to let a task's `attempts` climb past its first run. At the seeded
value, `attempts` reads `1` after the first run and stays there through
further re-runs.

### Watching what's in flight

Because the DB only ever sees the final row, the service keeps an in-memory
registry of its background jobs so you can see what it's working on:

```
GET /analyze/jobs                     queued + running jobs right now
GET /analyze/jobs?includeFinished=1   ...plus jobs finished in the last ~15 min
GET /analyze/jobs/{taskId}            every job for one task (finished included)
```

Each `POST /analyze` 202 now also returns a `jobId` you can match against
these lists. Job states are `queued` → `running` → `finished`, with
`outcome` (`success` / `no_result` / `failed`) and `errorType`/`errorText`
filled in once finished. Same auth as `/analyze` (`ai:analyze`).

This registry is per-process: it only knows about jobs accepted by the uvicorn
worker you're talking to, and it resets on restart. The service runs as a
single worker today, so in practice that's everything — but if you ever scale
to multiple workers, each will report only its own jobs.

### Sizing for a small box

`POST /analyze` returns instantly, but each job's real work is a `claude -p`
subprocess (a full Node.js process) that can run for minutes
(`CLAUDE_TIMEOUT_SECONDS`, default 300s). FastAPI's background tasks have no
concurrency limit of their own — every accepted request starts its subprocess
immediately — so firing many `/analyze` calls at once on a small instance
(e.g. an EC2 t3.small, 2GB RAM) can exhaust its memory/CPU and make the whole
service, including unrelated requests, stop responding.

Two things bound this:

- **`MAX_CONCURRENT_ANALYSES`** (default `3`) caps how many jobs are actively
  running their `claude` subprocess at the same time — see
  `app/services/concurrency.py`. Extra jobs wait in-process (visible as
  `queued` in `GET /analyze/jobs`) instead of all spawning a subprocess at
  once. Lower it further on a smaller box; raise it once you've confirmed the
  box has headroom. There's no universally correct number — watch memory
  under real load (`free -h`, or CloudWatch) and tune from there.
- Each job's DB session is now scoped tightly around the handful of queries it
  needs, never held open across the `claude` call itself. A session sitting
  idle for the length of that call, multiplied across every concurrent job,
  is what exhausts `DB_POOL_SIZE + DB_MAX_OVERFLOW` (30 connections by
  default) — and once that pool is exhausted, *every* request needing a
  connection blocks waiting for one, including an unrelated `/analyze`'s own
  task lookup. That's usually what "stops responding past N jobs" actually
  is, more than raw memory.

If you still need more throughput than one small box gives you, the honest
fix is a bigger instance (or more of them) rather than pushing
`MAX_CONCURRENT_ANALYSES` past what the box can hold — a `claude` subprocess
that gets OOM-killed mid-run just becomes a `failed` result instead of a slow
one.

### Auth

Two ways to authenticate, same shape as `gogig-detections`' own auth:

| Credential | Header | Access |
|---|---|---|
| Service API key | `X-API-Key: <GOGIG_AI_SERVICE_API_KEY>` | **Every** route — bypasses per-route permission checks entirely. |
| User JWT | `Authorization: Bearer <jwt>` | Only routes whose required permission is present in the JWT's `permissions` claim. |

Each protected route declares the permission it needs (`/analyze` needs
`ai:analyze`). A JWT missing that permission gets `403`; no credentials at
all, or an invalid/expired JWT, gets `401`. `/health` needs neither — it's
public, for health checks.

```bash
# service key — works on any route
curl -H "X-API-Key: $GOGIG_AI_SERVICE_API_KEY" ...

# user JWT — only works on routes this token's permissions cover
curl -H "Authorization: Bearer $JWT" ...
```

### Project layout

```
main.py                        FastAPI app, mounts the router
app/
  core/
    settings.py                 env vars, validated with pydantic-settings
    db.py                       SQLAlchemy engine/session
    auth.py                     service key + per-route JWT permission check
  routers/
    analyze.py                  POST /analyze, GET /analyze/jobs + the background job
  services/
    claude_runner.py            downloads images, runs headless claude
    job_registry.py             in-memory queued/running/finished job tracker
    task_action_results.py      writes the TaskActionResults row
  schemas.py                    request/response models
docs/
  ai-analysis-action.sql        one-time DB setup (see below)
```

## Setup

### 1. Prerequisites

- Python 3.12+
- [`uv`](https://docs.astral.sh/uv/) for dependency management
- The [`claude`](https://claude.com/claude-code) CLI installed and logged in
  on whatever box actually runs this service (it's invoked as a subprocess)
- Network access to the same MySQL database the rest of the gOGig backend uses

### 2. Install dependencies

```bash
uv sync
```

### 3. Configure environment

Copy `.env.example` to `.env` (or ask a teammate for the real one) and fill in:

| Variable | Required | Meaning |
|---|---|---|
| `DB_URL` | yes | SQLAlchemy MySQL URL, e.g. `mysql+pymysql://user:pass@host:3306/dbname` |
| `GOGIG_AI_SERVICE_API_KEY` | yes | Static service key accepted via `X-API-Key` — grants access to every route |
| `JWT_SECRET` | yes | HS256 shared secret for verifying user JWTs (must match whatever signs them) |
| `JWT_ALGORITHM` | no | Default `HS256` |
| `JWT_ISSUER` / `JWT_AUDIENCE` | no | If set, the token's `iss`/`aud` claim must match |
| `JWT_REQUIRE_EXP` | no | Default `true` — reject JWTs with no `exp` claim |
| `DB_POOL_SIZE` | no | Connection pool size (default `10`) |
| `DB_MAX_OVERFLOW` | no | Extra connections beyond the pool (default `20`) |
| `CLAUDE_BIN` | no | Path to the `claude` executable (default `claude`) |
| `CLAUDE_MODEL` | no | Override the model (default: whatever the CLI itself defaults to) |
| `CLAUDE_TIMEOUT_SECONDS` | no | Kill the `claude` subprocess after this long (default `300`) |
| `ANALYSIS_TMP_DIR` | no | Where downloaded images are staged (default `/tmp/gogig-ai-detections`) |
| `IMAGE_DOWNLOAD_TIMEOUT_SECONDS` | no | Per-image download timeout (default `30`) |

Missing or malformed required vars fail loudly at startup — see `app/core/settings.py`.

### 4. One-time database setup

`TaskActionResults.actionName` is a foreign key into `Actions`, so the
`ai_analysis` action has to exist there before the first write:

```bash
mysql ... < docs/ai-analysis-action.sql
```

### 5. Run it

```bash
uv run uvicorn main:app --reload --port 8000
```

### 6. Try it

```bash
curl -s -X POST http://127.0.0.1:8000/analyze \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $GOGIG_AI_SERVICE_API_KEY" \
  -d '{"taskId": "<a real taskId>", "prompt": "Reply with exactly: OK"}'
```

Then check the result:

```sql
SELECT status, propertyResult, resultMetadata, errorType, errorText
FROM TaskActionResults
WHERE taskId = '<that taskId>' AND actionName = 'ai_analysis';
```
