"""The two calls this worker makes against gogig-detections.

    GET  /ai-analysis/tasks?limit=&days=   the tasks waiting on an analysis
    POST /ai-analysis/results              one propertyName's answer

Auth is the static service key in X-API-Key — the same machine-to-machine
credential every other caller of that API uses.

Nothing here retries. A failed fetch just means the next poll tries again, and
a failed post is reported by the caller so the row stays `awaiting_ai` and the
work comes back round — which is the behaviour we want, rather than a worker
silently burning attempts against an endpoint that is down.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.worker.settings import settings

logger = logging.getLogger("worker.api")

TASKS_PATH = "/ai-analysis/tasks"
RESULTS_PATH = "/ai-analysis/results"


class DetectionsApiError(RuntimeError):
    """The call did not reach a 2xx. Carries the status and body when there was one."""

    def __init__(self, message: str, *, status: int | None = None, body: str | None = None):
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass(frozen=True)
class Call:
    """One model call: the images to send, and which itemType each came from."""
    call_key: str
    item_types: tuple[str, ...]
    image_urls: tuple[str, ...]


@dataclass(frozen=True)
class Analysis:
    """One propertyName's work for one task — and the unit a result is posted
    in, because gogig-detections clears stale flags once per request and
    decides manualProcess from every photo under the propertyName."""
    property_name: str
    item_type: str
    combined_call: bool
    prompt: str
    calls: tuple[Call, ...]
    missing_item_types: tuple[str, ...]


@dataclass(frozen=True)
class Task:
    task_id: str
    gig_id: str | None
    job_type: str | None
    brand: str
    submitted_at: str | None
    analyses: tuple[Analysis, ...]


def _headers() -> dict:
    return {"X-API-Key": settings.detections_api_key, "Content-Type": "application/json"}


def _client() -> httpx.Client:
    return httpx.Client(timeout=settings.http_timeout_seconds, follow_redirects=True)


def fetch_tasks(limit: int | None = None, days: int | None = None) -> list[Task]:
    """The tasks waiting on an analysis, oldest first. [] when there is none."""
    url = f"{settings.detections_base_url}{TASKS_PATH}"
    params = {"limit": limit or settings.batch_size, "days": days or settings.window_days}
    try:
        with _client() as client:
            response = client.get(url, params=params, headers=_headers())
    except httpx.HTTPError as e:
        raise DetectionsApiError(f"{url} unreachable: {e}") from e

    if response.status_code >= 300:
        raise DetectionsApiError(f"{url} returned {response.status_code}",
                                 status=response.status_code, body=response.text[:500])

    body = response.json()
    if body.get("skipped"):
        # Rows that are waiting but have nothing runnable (a propertyName
        # dropped from the gig's config, photos gone). They stay awaiting_ai
        # and will keep showing up here, so they are worth noticing.
        logger.warning("detections reported %d unrunnable row(s): %s",
                       len(body["skipped"]), body["skipped"][:5])
    return [_as_task(entry) for entry in body.get("tasks", [])]


def _as_task(entry: dict) -> Task:
    return Task(
        task_id=entry["taskId"],
        gig_id=entry.get("gigId"),
        job_type=entry.get("jobType"),
        brand=entry.get("brand") or "",
        submitted_at=entry.get("submittedAt"),
        analyses=tuple(
            Analysis(
                property_name=a["propertyName"],
                item_type=a["itemType"],
                combined_call=bool(a.get("combinedCall")),
                prompt=a["prompt"],
                calls=tuple(
                    Call(call_key=c["callKey"],
                         item_types=tuple(c.get("itemTypes") or ()),
                         image_urls=tuple(c.get("imageUrls") or ()))
                    for c in a.get("calls", [])
                ),
                missing_item_types=tuple(a.get("missingItemTypes") or ()),
            )
            for a in entry.get("analyses", [])
        ),
    )


def post_result(task_id: str, property_name: str, answers: list[dict]) -> dict:
    """Post one propertyName's answers. `answers` is
    [{callKey, response?, durationMs?, errorType?, errorText?}].

    Every call of the propertyName goes in ONE request: gogig-detections clears
    the previous run's flags once per request and decides manualProcess from
    every photo, so splitting them would let a clean photo un-flag a sibling's
    issue (it merges partial posts defensively, but one request is the shape
    this is meant to be used in).
    """
    url = f"{settings.detections_base_url}{RESULTS_PATH}"
    payload = {"taskId": task_id, "propertyName": property_name,
               "worker": settings.worker_name, "answers": answers}
    try:
        with _client() as client:
            response = client.post(url, json=payload, headers=_headers())
    except httpx.HTTPError as e:
        raise DetectionsApiError(f"{url} unreachable: {e}") from e

    if response.status_code >= 300:
        raise DetectionsApiError(f"{url} returned {response.status_code}",
                                 status=response.status_code, body=response.text[:500])
    return response.json()


def waiting() -> dict:
    """Queue depth, for the startup log and `--status`."""
    url = f"{settings.detections_base_url}/ai-analysis/waiting"
    try:
        with _client() as client:
            response = client.get(url, params={"days": settings.window_days},
                                  headers=_headers())
    except httpx.HTTPError as e:
        raise DetectionsApiError(f"{url} unreachable: {e}") from e

    # Checked explicitly rather than with raise_for_status(): that raises an
    # HTTPStatusError, which is itself an httpx.HTTPError, so it would be
    # caught above and reported as "unreachable" with no status — losing the
    # 401 that tells an operator the key is wrong rather than the host down.
    if response.status_code >= 300:
        raise DetectionsApiError(f"{url} returned {response.status_code}",
                                 status=response.status_code, body=response.text[:500])
    return response.json()
