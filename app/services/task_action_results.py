"""Writes this service's one action (`ai_analysis`) into TaskActionResults,
mirroring gogig-detections' app/task_action_results.py _upsert: same
INSERT ... ON DUPLICATE KEY UPDATE shape, same (taskId, itemType, propertyName)
unique key (uxUnit — actionName is a plain FK'd column, not part of the key
itself), same JSON_MERGE_PATCH-by-default resultMetadata.

propertyName is per-call, not fixed: a gig's GigDetails.propertyNameConfig can
name several distinct analyses (findLeads, wallPaintingAnalysis, ...) on one
task, each dispatched as its own /analyze request carrying its own
propertyName (see app/schemas.py's AnalyzeRequest) — each needs its own row,
which is exactly what varying propertyName in the unique key buys. settings.
PROPERTY_NAME is only the schema-level default for callers that don't send
one.
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.settings import ACTION_NAME, PROPERTY_NAME
from app.services.validation_reason_api import (
    ValidationReasonApiError,
    apply_validation_reasons,
)

logger = logging.getLogger("task_action_results")

UNSET = object()


def task_exists(db: Session, task_id: str) -> bool:
    row = db.execute(
        text("SELECT 1 FROM Tasks WHERE taskId = :t"), {"t": task_id}
    ).first()
    return row is not None


def fetch_task_gig_id(db: Session, task_id: str) -> str | None:
    """The task's gigId, which may itself be NULL (Tasks.gigId is nullable).
    Call task_exists() first for the caller's 404 — a None return here does
    NOT mean "not found"."""
    row = db.execute(
        text("SELECT gigId FROM Tasks WHERE taskId = :t"), {"t": task_id}
    ).first()
    return row[0] if row else None


def upsert_result(
    db: Session,
    task_id: str,
    item_type: str,
    *,
    property_name: str = PROPERTY_NAME,
    status: str | None = UNSET,
    property_result: str | None = UNSET,
    reason: str | None = UNSET,
    result_metadata: dict | None = None,
    replace_metadata: bool = False,
    error_type: str | None = None,
    error_text: str | None = None,
    duration_ms: int | None = None,
    gig_id: str | None = None,
    manual_process: int | None = None,
) -> None:
    """Only the fields actually passed are written — pass `reason=None`
    explicitly to clear a stale value, or leave it out to not touch it.

    manual_process: queue this row for manual review (TaskActionResults.
    manualProcess) — e.g. set by a propertyName's validation-flag evaluator
    (see validation_flags.py) when the parsed response trips one of its
    flags. Left untouched (not written) when None, same UNSET-style
    semantics as the other optional fields above."""
    fields: dict = {}
    if status is not UNSET:
        fields["status"] = status
    if property_result is not UNSET:
        fields["propertyResult"] = property_result
    if reason is not UNSET:
        fields["reason"] = reason
    if result_metadata:
        fields["resultMetadata"] = result_metadata
    if manual_process is not None:
        fields["manualProcess"] = manual_process
    if status == "failed":
        fields["errorType"] = error_type
        fields["errorText"] = error_text
    elif status is not UNSET:
        fields["errorType"] = None
        fields["errorText"] = None
    if duration_ms is not None:
        fields["durationMs"] = duration_ms

    cols = ["taskId", "actionName", "itemType", "propertyName", "gigId"]
    vals = [
        ":t",
        ":actionName",
        ":i",
        ":p",
        "(SELECT g.gigId FROM GigDetails g WHERE g.gigId = :g)",
    ]
    params = {
        "t": task_id,
        "actionName": ACTION_NAME,
        "i": item_type,
        "p": property_name,
        "g": gig_id,
    }
    sets = ["gigId = COALESCE(new.gigId, TaskActionResults.gigId)"]

    for name, value in fields.items():
        if name == "resultMetadata":
            cols.append(name)
            vals.append("CAST(:md AS JSON)")
            params["md"] = json.dumps(value, default=str)
            sets.append(
                "resultMetadata = new.resultMetadata"
                if replace_metadata
                else "resultMetadata = JSON_MERGE_PATCH("
                "COALESCE(TaskActionResults.resultMetadata, JSON_OBJECT()), new.resultMetadata)"
            )
        else:
            cols.append(name)
            vals.append(f":{name}")
            params[name] = value
            sets.append(f"{name} = new.{name}")

    db.execute(
        text(
            f"INSERT INTO TaskActionResults ({', '.join(cols)}) VALUES ({', '.join(vals)}) AS new"
            f" ON DUPLICATE KEY UPDATE {', '.join(sets)}"
        ),
        params,
    )
    db.commit()


def raise_validation_reasons(
    db: Session,
    task_id: str,
    gig_id: str | None,
    item_type: str,
    action_name: str,
    validation_codes: list[str],
) -> None:
    """Raise one or more validationCodes against a task, e.g. the flags a
    propertyName's evaluator derived from its parsed response (see
    validation_flags.py).

    Resolves each validationCode to a reasonId from the pre-seeded
    ValidationReason catalog (a plain read — never grown dynamically; a
    code with no matching row is logged and skipped, not auto-created),
    then POSTs the resolved reasonIds to gogig-api-nestjs' /applyTask
    ValidationReasonsAndFlagging via validation_reason_api.py.

    This does NOT write TaskValidationReason directly — that row, and the
    Tasks.isAnswerValid/isWarned/taskValidation flags it drives, belong to
    the backend, which applies GigDetails.validationConfig's severity rules
    (error/warn/info) in one transaction. Writing the row from here instead
    would skip that severity resolution entirely and leave
    Tasks.taskValidation never updated (see validation_reason_api.py's
    module docstring). A missing gig_id or an API failure is logged and
    swallowed, same as everywhere else in this flow a Slack-alertable
    failure must never roll back a result that already committed.
    """
    if not validation_codes:
        return

    if not gig_id:
        logger.warning(
            "task=%s has no gigId, cannot raise validation reasons %s",
            task_id, validation_codes,
        )
        return

    reason_ids = []
    for code in validation_codes:
        reason_id = db.execute(
            text("SELECT reasonId FROM ValidationReason WHERE validationCode = :c LIMIT 1"),
            {"c": code},
        ).scalar()
        if reason_id is None:
            logger.warning(
                "validationCode=%s not in ValidationReason catalog, skipping (task=%s)",
                code, task_id,
            )
            continue
        reason_ids.append(reason_id)

    if not reason_ids:
        return

    try:
        apply_validation_reasons(
            gig_id, task_id, reason_ids, type_name=item_type, action_name=action_name
        )
    except ValidationReasonApiError:
        logger.exception(
            "failed to apply validation reasons task=%s gig=%s codes=%s",
            task_id, gig_id, validation_codes,
        )
