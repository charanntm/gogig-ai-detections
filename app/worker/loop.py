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
from pathlib import Path

from app.worker import alerting, detections_api
from app.worker.detections_api import DetectionsApiError
from app.worker.settings import settings

logger = logging.getLogger("worker.loop")

_stop = threading.Event()

# How long the idle sleep can go without noticing the stop file. Short enough
# that stopping an idle worker feels immediate, rather than waiting out the
# full idle interval (up to 5 minutes by default).
_STOP_POLL_SECONDS = 5.0


def stop_file_reason() -> str | None:
    """Why the stop file says to stop, or None when there is no stop file.

    Returns a reason string (its contents, or a default) rather than a bool so
    the log says who stopped it and why — useful when a worker is found not
    running and nobody remembers asking for that.
    """
    if not settings.stop_file:
        return None
    path = Path(settings.stop_file).expanduser()
    try:
        if not path.exists():
            return None
        note = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        # Present but unreadable — no permission, or someone made a directory
        # there instead of a file. Still a stop request: anything at this path
        # is far more likely to be an attempt to stop the worker than a
        # coincidence, and ignoring it is the dangerous direction.
        return f"{path} exists but could not be read"
    return note or f"{path} exists"


def should_stop() -> tuple[bool, str | None]:
    """(stop?, why). Checked between tasks and between polls, never during a
    model call — the point is to finish the analysis in hand, not abandon it."""
    if _stop.is_set():
        return True, None
    reason = stop_file_reason()
    if reason is not None:
        return True, reason
    return False, None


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
        # Counted, not alerted on immediately — see alerting.failure. A laptop
        # on home wifi drops a poll now and then and recovers on the next one.
        alerting.failure("detections API", str(e), Endpoint=e.status or "unreachable")
        return 0

    # A poll that got an answer clears the streak even when the queue was
    # empty: the API is up, which is what that alert is about.
    alerting.recovery("detections API")

    if not tasks:
        return 0

    logger.info("picked up %d task(s)", len(tasks))
    processed = 0
    for task in tasks:
        stop, why = should_stop()
        if stop:
            logger.info("stopping before task=%s%s — the rest of this batch stays"
                        " awaiting_ai and comes back on the next run",
                        task.task_id, f" ({why})" if why else "")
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
    while True:
        stop, why = should_stop()
        if stop:
            if why:
                logger.info("stop file: %s", why)
            break
        processed = run_once()
        if processed:
            interval = settings.poll_interval_seconds
            continue  # straight back for the next batch
        interval = min(interval * 2, settings.idle_max_interval_seconds)
        logger.debug("nothing waiting, sleeping %.0fs", interval)
        _sleep(interval)
    logger.info("stopped")


def _sleep(seconds: float) -> None:
    """Wait, in slices, so a stop file put there during an idle stretch is
    noticed in seconds rather than at the end of the interval."""
    remaining = seconds
    while remaining > 0:
        slice_seconds = min(_STOP_POLL_SECONDS, remaining)
        if _stop.wait(slice_seconds):
            return
        if stop_file_reason() is not None:
            return
        remaining -= slice_seconds
