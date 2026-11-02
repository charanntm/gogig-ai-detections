"""In-memory registry of /analyze background jobs, so an operator can see
what is in flight without querying TaskActionResults (which only ever gets
the FINAL row -- there is no pending/running placeholder there).

Scope: one process. FastAPI's BackgroundTasks run inside the uvicorn worker
that accepted the request, so this registry only knows about the jobs of
the worker answering GET /analyze/jobs. The service runs as a single
process today (README: `uvicorn main:app`); if it is ever scaled to
multiple workers, each worker reports only its own jobs.

Lifecycle of one entry:
    queued   -> added when POST /analyze returns 202 (job accepted, not yet
                picked up by the background runner)
    running  -> the background runner has started on it
    finished -> terminal; `outcome` says success/no_result/failed

Finished entries are kept for a while (see FINISHED_RETENTION) so a caller
that polls just after completion still sees the outcome, then dropped.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field

FINISHED_RETENTION_SECONDS = 15 * 60
MAX_FINISHED = 500


@dataclass
class Job:
    jobId: str
    taskId: str
    itemType: str
    propertyName: str
    itemTypes: list[str]
    imageCount: int
    state: str = "queued"           # queued | running | finished
    outcome: str | None = None      # success | no_result | failed (finished only)
    errorType: str | None = None
    errorText: str | None = None
    queuedAt: float = field(default_factory=time.time)
    startedAt: float | None = None
    finishedAt: float | None = None


class JobRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}

    def add(
        self,
        task_id: str,
        item_type: str,
        property_name: str,
        item_types: list[str],
        image_count: int,
    ) -> str:
        job = Job(
            jobId=uuid.uuid4().hex,
            taskId=task_id,
            itemType=item_type,
            propertyName=property_name,
            itemTypes=list(item_types),
            imageCount=image_count,
        )
        with self._lock:
            self._jobs[job.jobId] = job
            self._prune_locked()
        return job.jobId

    def mark_running(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.state = "running"
                job.startedAt = time.time()

    def mark_finished(
        self,
        job_id: str,
        outcome: str,
        error_type: str | None = None,
        error_text: str | None = None,
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.state = "finished"
                job.outcome = outcome
                job.errorType = error_type
                job.errorText = error_text
                job.finishedAt = time.time()

    def list(self, task_id: str | None = None, include_finished: bool = False) -> list[dict]:
        with self._lock:
            self._prune_locked()
            jobs = [
                j for j in self._jobs.values()
                if (include_finished or j.state != "finished")
                and (task_id is None or j.taskId == task_id)
            ]
        jobs.sort(key=lambda j: j.queuedAt)
        return [_serialize(j) for j in jobs]

    def _prune_locked(self) -> None:
        """Drop finished entries older than the retention window, and cap the
        finished backlog so a long-running process can't grow unbounded."""
        now = time.time()
        finished = [
            j for j in self._jobs.values()
            if j.state == "finished" and j.finishedAt is not None
        ]
        for j in finished:
            if now - j.finishedAt > FINISHED_RETENTION_SECONDS:
                self._jobs.pop(j.jobId, None)
        finished = [j for j in finished if j.jobId in self._jobs]
        if len(finished) > MAX_FINISHED:
            finished.sort(key=lambda j: j.finishedAt or 0)
            for j in finished[: len(finished) - MAX_FINISHED]:
                self._jobs.pop(j.jobId, None)


def _serialize(job: Job) -> dict:
    d = asdict(job)
    now = time.time()
    if job.state == "queued":
        d["elapsedSeconds"] = round(now - job.queuedAt, 1)
    elif job.state == "running" and job.startedAt is not None:
        d["elapsedSeconds"] = round(now - job.startedAt, 1)
    elif job.finishedAt is not None and job.startedAt is not None:
        d["elapsedSeconds"] = round(job.finishedAt - job.startedAt, 1)
    else:
        d["elapsedSeconds"] = None
    return d


registry = JobRegistry()
