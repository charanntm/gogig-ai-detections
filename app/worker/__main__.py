"""`python -m app.worker` — the entry point.

    python -m app.worker                 poll until stopped
    python -m app.worker --once          one poll, then exit (cron / a smoke test)
    python -m app.worker --dry-run       run the model, post nothing
    python -m app.worker --status        queue depth and preflight only
    python -m app.worker --limit 1       smaller batch than WORKER_BATCH_SIZE

Both dependencies are checked before the first task rather than on it: a wrong
DETECTIONS_BASE_URL or an unpulled model would otherwise show up as every row
failing one at a time, with a dozen `failed` rows to clean up afterwards.
"""
from __future__ import annotations

import argparse
import logging
import sys

from app.worker import detections_api, loop, ollama_runner
from app.worker.detections_api import DetectionsApiError
from app.worker.settings import settings


def configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # httpx logs every request at INFO, which buries the worker's own lines.
    logging.getLogger("httpx").setLevel(logging.WARNING)


def preflight(log: logging.Logger) -> bool:
    """Both ends reachable? Returns False with a readable reason, rather than
    a traceback, so a misconfigured laptop is obvious."""
    ok = True
    try:
        log.info("ollama: %s", ollama_runner.check_available())
    except ollama_runner.OllamaError as e:
        log.error("ollama is not usable (%s): %s", e.error_type, e)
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
        if e.status in (401, 403):
            log.error("that is an auth failure — check DETECTIONS_API_KEY against"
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
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    configure_logging(args.verbose)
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

    if not preflight(log):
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
