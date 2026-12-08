"""`python -m app.worker` — the entry point.

    python -m app.worker                 poll until stopped
    python -m app.worker --once          one poll, then exit (cron / a smoke test)
    python -m app.worker --dry-run       run the model, post nothing
    python -m app.worker --status        queue depth and preflight only
    python -m app.worker --limit 1       smaller batch than WORKER_BATCH_SIZE
    python -m app.worker --log-file -    console only, no file

Logs go to the console AND to WORKER_LOG_FILE (default logs/worker.log,
rotating) — the worker runs unattended on a laptop with no CloudWatch behind
it, so an overnight failure has to survive the terminal being closed.

Both dependencies are checked before the first task rather than on it: a wrong
DETECTIONS_BASE_URL or an unpulled model would otherwise show up as every row
failing one at a time, with a dozen `failed` rows to clean up afterwards.
"""
from __future__ import annotations

import argparse
import logging
import sys

from app.worker import (alerting, detections_api, logging_setup, loop,
                        ollama_runner)
from app.worker.detections_api import DetectionsApiError
from app.worker.settings import settings


# What preflight found wrong, for the alert body.
problems: list[str] = []


def preflight(log: logging.Logger) -> bool:
    """Both ends reachable? Returns False with a readable reason, rather than
    a traceback, so a misconfigured laptop is obvious."""
    ok = True
    problems.clear()
    try:
        log.info("ollama: %s", ollama_runner.check_available())
    except ollama_runner.OllamaError as e:
        log.error("ollama is not usable (%s): %s", e.error_type, e)
        problems.append(f"ollama ({e.error_type}): {e}")
        ok = False

    try:
        depth = detections_api.waiting()
        log.info("detections: %s · %s task(s) waiting in the last %s day(s)"
                 " (%s waiting in total)",
                 settings.detections_base_url, depth.get("tasksInWindow"),
                 depth.get("windowDays"), depth.get("tasksAll"))
        oldest = depth.get("oldestWaitingSeconds")
        if oldest:
            log.info("oldest task has been waiting %.1f hour(s)", oldest / 3600)
    except DetectionsApiError as e:
        log.error("gogig-detections is not reachable: %s", e)
        problems.append(f"gogig-detections: {e}")
        if e.status in (401, 403):
            log.error("that is an auth failure — check DETECTIONS_API_KEY against"
                      " gogig-detections' SERVICE_API_KEY")
            problems.append("auth failure — check DETECTIONS_API_KEY against"
                            " gogig-detections' SERVICE_API_KEY")
        ok = False
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.worker",
                                     description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true",
                        help="one poll, then exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="run the model but post nothing back")
    parser.add_argument("--status", action="store_true",
                        help="preflight and queue depth only, run nothing")
    parser.add_argument("--limit", type=int, default=None,
                        help=f"tasks per poll (1-10, default {settings.batch_size})")
    parser.add_argument("--log-file", default=None, metavar="PATH",
                        help="override WORKER_LOG_FILE; '-' for console only")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    log_file = None if args.log_file is None else (
        "" if args.log_file == "-" else args.log_file)
    written_to = logging_setup.configure(args.verbose, log_file)
    log = logging.getLogger("worker")

    if args.dry_run:
        settings.dry_run = True
    if args.limit is not None:
        if not 1 <= args.limit <= 10:
            parser.error("--limit must be between 1 and 10")
        settings.batch_size = args.limit

    log.info("worker %r · model %s · batch %d · window %dd%s",
             settings.worker_name, settings.ollama_model, settings.batch_size,
             settings.window_days, " · DRY RUN" if settings.dry_run else "")
    # Logged, not just returned, so the first thing in the file says which file
    # it is — useful when someone is handed a log and asked where it came from.
    log.info("logging to %s", written_to.resolve() if written_to else "the console only")

    # Before preflight on purpose: a laptop told to stay stopped should not
    # also fire a "will not start" alert for an Ollama that is deliberately
    # off. Exit 0, not 1 — Task Scheduler restarts on failure, so a non-zero
    # here would have it relaunching every couple of minutes forever against a
    # stop file that is doing its job.
    reason = loop.stop_file_reason()
    if reason is not None:
        log.info("not starting: %s", reason)
        log.info("delete that file to let the worker run again")
        return 0

    if not preflight(log):
        # --status is somebody asking a question, not the worker failing to come
        # up: they are reading this output right now, so paging the channel
        # because they looked would be noise. Only a real start alerts.
        if args.status:
            log.error("not alerting: --status is a read-only check")
            return 1
        # Immediately, with no streak to cross: the worker is exiting, so there
        # is no second occurrence coming. A laptop that reboots into a bad
        # config would otherwise sit there doing nothing, silently.
        alerting.fatal("preflight", "\n".join(problems),
                       Model=settings.ollama_model,
                       Detections=settings.detections_base_url)
        return 1
    if args.status:
        return 0

    loop.install_signal_handlers()
    if args.once:
        processed = loop.run_once()
        log.info("processed %d task(s)", processed)
        return 0

    loop.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
