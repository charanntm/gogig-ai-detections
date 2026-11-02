"""Client for gogig-api-nestjs `POST /applyTaskValidationReasonsAndFlagging`.

Mirrors gogig-detections/app/services/validation_reason_api.py exactly: same
endpoint, same payload shape, same reasoning. `TaskValidationReason` rows and
the `Tasks.isAnswerValid` / `isWarned` / `taskValidation` flags they drive
belong to the backend, not to this service — it applies the gig's
`GigDetails.validationConfig` severity rules (error/warn/info) and updates
those Tasks columns in one transaction. Writing the row directly from here
(as an earlier version of this file's caller did) means two services decide
the same invariant separately, and `Tasks.taskValidation` never gets updated
at all, since only the backend's own write path touches it.

Unlike gogig-detections' client, there's no collecting()/batching layer here
-- this service processes one task per /analyze request, so one immediate
POST per flagged result is proportionate; the batching machinery exists
there for cron sweeps over hundreds of tasks, which doesn't apply here.
"""
from __future__ import annotations

import logging

import httpx

from app.core.settings import settings

logger = logging.getLogger("validation_reason_api")

PATH = "/applyTaskValidationReasonsAndFlagging"
TIMEOUT_SECONDS = 30


class ValidationReasonApiError(RuntimeError):
    """The call did not reach a 2xx. Carries the status and body when there was one."""

    def __init__(self, message: str, *, status: int | None = None, body: str | None = None):
        super().__init__(message)
        self.status = status
        self.body = body


def clear_validation_reasons(gig_id: str, task_id: str, reason_ids: list[str]) -> dict:
    """Remove the given reasonIds from one task (the endpoint's `clearReasons`
    mode). The backend deletes those TaskValidationReason rows and recomputes
    the task's isAnswerValid / isWarned / taskValidation from whatever reasons
    remain -- so this is also what un-flags a task whose last run flagged it.
    A reasonId the task doesn't carry is a no-op server-side (idempotent).
    Raises ValidationReasonApiError on failure."""
    if not gig_id:
        raise ValidationReasonApiError("gig_id is required")
    if not reason_ids:
        return {}
    return _post({"gigId": gig_id, "Tasks": [{"id": task_id, "clearReasons": reason_ids}]})


def apply_validation_reasons(
    gig_id: str,
    task_id: str,
    reason_ids: list[str],
    *,
    type_name: str | None = None,
    action_name: str | None = None,
) -> dict:
    """POST one task's reasons. Raises ValidationReasonApiError on failure.

    The gig's validationConfig must say what each reasonId's validationCode
    means (error/warn/info) — a code it doesn't configure writes nothing and
    is counted/alerted server-side as `skipped`. A 2xx here only means the
    CALL succeeded, not that every reason was applied; see the response
    body's `applied`/`skipped` counts for that.
    """
    if not gig_id:
        raise ValidationReasonApiError("gig_id is required")
    if not reason_ids:
        return {}

    metadata = {}
    if type_name:
        metadata["typeName"] = type_name
    if action_name:
        metadata["actionName"] = action_name

    reasons = []
    for reason_id in reason_ids:
        entry: dict = {"reasonId": reason_id}
        if metadata:
            entry["metadata"] = metadata
        reasons.append(entry)

    return _post({"gigId": gig_id, "Tasks": [{"id": task_id, "reasons": reasons}]})


def _post(payload: dict) -> dict:
    base = settings.gogig_api_base_url
    key = settings.gogig_api_service_key
    if not base:
        raise ValidationReasonApiError("GOGIG_API_BASE_URL is not set")
    if not key:
        raise ValidationReasonApiError("GOGIG_API_SERVICE_KEY is not set")
    url = f"{base}{PATH}"

    try:
        response = httpx.post(
            url,
            json=payload,
            headers={"X-API-Key": key, "Content-Type": "application/json"},
            timeout=TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as err:
        raise ValidationReasonApiError(f"{url} unreachable: {err}") from err

    if response.status_code >= 300:
        raise ValidationReasonApiError(
            f"{url} returned {response.status_code}",
            status=response.status_code,
            body=response.text[:500],
        )
    return response.json()
