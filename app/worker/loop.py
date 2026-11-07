"""Poll, process, back off, shut down cleanly.

Sequential by design: the model is the bottleneck and it is one local process
with one GPU behind it, so running two analyses at once would make both slower
rather than finishing sooner. There is no in-process queue or thread pool here
for the same reason — unlike the FastAPI service, which needed
app/services/concurrency.py to cap what arrived all at once.
"""
from __future__ import annotations

import logging
import signal
import threading

from app.worker import detections_api
from app.worker.detections_api import DetectionsApiError
from app.worker.settings import settings

logger = logging.getLogger("worker.loop")

_stop = threading.Event()


def request_stop(*_args) -> None:
    """Finish the task in hand, then exit. Hooked to SIGINT/SIGTERM so a
    Ctrl-C or a service restart does not abandon an analysis mid-run and leave
    its row `awaiting_ai` after the model already did the work."""
    if not _stop.is_set():
        logger.info("stop requested — finishing the current task, then exiting")
    _stop.set()


def install_signal_handlers() -> None:
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, request_stop)
        except (ValueError, OSError):  # not the main thread, or not supported
            logger.debug("could not install a handler for %s", sig)


def run_once() -> int:
    """One poll. Returns how many tasks were processed."""
    from app.worker.runner import run_task

    try:
        tasks = detections_api.fetch_tasks()
    except DetectionsApiError as e:
        logger.error("could not fetch tasks: %s", e)
        return 0

    if not tasks:
        return 0

    logger.info("picked up %d task(s)", len(tasks))
    processed = 0
    for task in tasks:
        if _stop.is_set():
            logger.info("stopping before task=%s", task.task_id)
            break
        run_task(task)
        processed += 1
    return processed


def run_forever() -> None:
    """Poll until told to stop.

    An empty queue doubles the wait up to the idle ceiling, so an idle laptop
    is not polling every 30s all night; any work at all resets it and the next
    poll is immediate, since a batch of 10 usually means more behind it.
    """
    interval = settings.poll_interval_seconds
    while not _stop.is_set():
        processed = run_once()
        if processed:
            interval = settings.poll_interval_seconds
            continue  # straight back for the next batch
        interval = min(interval * 2, settings.idle_max_interval_seconds)
        logger.debug("nothing waiting, sleeping %.0fs", interval)
        _stop.wait(interval)
    logger.info("stopped")
