"""Caps how many /analyze background jobs are actively running a `claude`
subprocess at the same time.

FastAPI's BackgroundTasks has no concurrency limit of its own -- every
accepted request's job starts immediately, each spawning a full Node.js
`claude` subprocess (see app/services/claude_runner.py) that can run for
minutes. On a memory-constrained box (e.g. an EC2 t3.small with 2GB RAM),
firing more than a handful of these at once exhausts memory/CPU well before
anything else does, and the box stops being able to serve ANY request --
including ones that have nothing to do with /analyze, like /health.

This is a plain in-process semaphore, not a real task queue: a job that
can't get a slot just blocks the background-task thread it's already
running on until one frees up (see app/routers/analyze.py's
_process_analysis, which acquires it before doing any work). That's enough
for this service's shape -- jobs are already fire-and-forget with no
ordering guarantee -- without taking on Redis/Celery/etc. for a single-box
deployment. It resets on restart, same as app/services/job_registry.py,
and is per-process for the same reason (see that module's docstring).
"""
from __future__ import annotations

import threading

from app.core.settings import settings

# A BoundedSemaphore so a stray extra release() (a bug, not expected) raises
# loudly instead of silently growing the effective limit.
analysis_slots = threading.BoundedSemaphore(settings.max_concurrent_analyses)
