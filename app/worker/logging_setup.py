"""Worker logging: the console plus a rotating file.

The worker runs unattended on a laptop — no CloudWatch, and often no terminal
still open by the time something is worth reading. basicConfig alone would put
an overnight failure in a scrollback buffer that is gone by morning, so
everything also goes to a file that survives a restart.

Rotating, not append-forever: at DEBUG the model's own answers get logged, and
a worker left running for weeks would otherwise quietly fill the disk the model
needs for its weights.
"""
from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

from app.worker.settings import settings

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
# Full date in the file (it outlives the day it was written); clock only on the
# console, where you already know what day it is.
_FILE_DATEFMT = "%Y-%m-%d %H:%M:%S"
_CONSOLE_DATEFMT = "%H:%M:%S"


def configure(verbose: bool = False, log_file: str | None = None) -> Path | None:
    """Wire up both handlers. Returns the file being written, or None.

    A file that cannot be opened is reported and skipped rather than fatal:
    losing the log is worth noticing, but it is not a reason to stop analysing
    tasks.
    """
    level = logging.DEBUG if verbose else getattr(
        logging, settings.log_level.upper(), logging.INFO)

    root = logging.getLogger()
    root.setLevel(level)
    # Replace rather than add, so calling this twice (tests, a re-exec) does
    # not duplicate every line.
    for handler in list(root.handlers):
        root.removeHandler(handler)

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter(_FORMAT, datefmt=_CONSOLE_DATEFMT))
    root.addHandler(console)

    # httpx logs every request at INFO, which buries the worker's own lines.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    target = log_file if log_file is not None else settings.log_file
    if not target:
        return None

    path = Path(target).expanduser()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            path,
            maxBytes=settings.log_max_bytes,
            backupCount=settings.log_backup_count,
            # Explicit utf-8: Windows defaults to cp1252, and the prompts and
            # model answers carry em-dashes and other non-latin-1 characters
            # that would raise UnicodeEncodeError mid-log.
            encoding="utf-8",
        )
    except OSError as e:
        logging.getLogger("worker.log").error(
            "could not open the log file %s (%s) — console only", path, e)
        return None

    file_handler.setFormatter(logging.Formatter(_FORMAT, datefmt=_FILE_DATEFMT))
    root.addHandler(file_handler)
    return path
