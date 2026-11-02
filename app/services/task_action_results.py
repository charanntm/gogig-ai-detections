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

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.core.settings import ACTION_NAME, PROPERTY_NAME
from app.services.validation_reason_api import (
    ValidationReasonApiError,
    apply_validation_reasons,
    clear_validation_reasons,
)

logger = logging.getLogger("task_action_results")

UNSET = object()

# An actionName with no Actions row at all gets exactly one try -- no silent
# unbounded growth just because the table hasn't caught up. Matches
# gogig-detections' own _DEFAULT_MAX_ATTEMPTS; in practice unreachable here
# since actionName is a NOT NULL FK into Actions (see docs/
# ai-analysis-action.sql), so the row must already exist for any write to
# land at all -- this is a defensive fallback, not the normal path.
_DEFAULT_MAX_ATTEMPTS = 1


def _max_attempts(db: Session, action_name: str) -> int:
    """Actions.maxAttempts for this actionName -- the ceiling `attempts`
    is capped at (see upsert_result's count_attempt). Queried fresh each
    call, not cached: ops can raise ai_analysis's maxAttempts in the
    Actions table (it's seeded at 1 -- see docs/ai-analysis-action.sql)
    without a redeploy, same as gogig-detections' own
    _action_retry_config does for its retry ceiling."""
    row = db.execute(
        text("SELECT maxAttempts FROM Actions WHERE actionName = :a"),
        {"a": action_name},
    ).first()
    if row is None:
        logger.warning(
            "no Actions row for actionName=%s, defaulting maxAttempts=%d",
            action_name, _DEFAULT_MAX_ATTEMPTS,
        )
        return _DEFAULT_MAX_ATTEMPTS
    return int(row[0])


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
    count_attempt: bool = False,
    run_started_ms: int | None = None,
) -> None:
    """Only the fields actually passed are written — pass `reason=None`
    explicitly to clear a stale value, or leave it out to not touch it.

    manual_process: queue this row for manual review (TaskActionResults.
    manualProcess) — e.g. set by a propertyName's validation-flag evaluator
    (see validation_flags.py) when the parsed response trips one of its
    flags. Left untouched (not written) when None, same UNSET-style
    semantics as the other optional fields above.

    count_attempt: mirrors gogig-detections' task_action_results._upsert --
    bumps TaskActionResults.attempts by one via a SQL expression, so a
    concurrent writer's increment is never lost to a stale read-modify-
    write, capped at this actionName's Actions.maxAttempts (looked up
    fresh each call -- see _max_attempts) rather than a fixed ceiling, so
    raising that column in the Actions table is all it takes to let a
    task accumulate more tracked attempts. This service has no retry/
    backoff subsystem of its own (ai_analysis's one /analyze call either
    lands a terminal status or doesn't -- there's no internal retry), so
    unlike gogig-detections' streak-reset semantics, attempts here is a
    plain "how many times has this propertyName been run for this task"
    counter, up to that cap: every terminal write counts, success or
    failure alike, and a clean re-run never resets it back down. At
    today's seeded maxAttempts=1 (docs/ai-analysis-action.sql) this means
    attempts reads 1 after the first run and stays there through further
    re-runs -- raise that column's value to track more.

    run_started_ms: epoch-ms this run started (NOT when the write lands --
    Claude can take a while) -- written to TaskActionResults.lastRunAt so
    the ops dashboards that already read it (gogig-detections'
    action_review/dashboard) show real data for ai_analysis rows instead
    of it sitting NULL forever.

    Every caller in app/routers/analyze.py passes both of these on its one
    terminal upsert_result() call per request, so attempts advances by
    exactly one per /analyze run -- never zero (silently untracked) or
    more than one (double-counted)."""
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

    if count_attempt:
        cols.append("attempts")
        vals.append("1")
        params["maxAttempts"] = _max_attempts(db, ACTION_NAME)
        sets.append("attempts = LEAST(TaskActionResults.attempts + 1, :maxAttempts)")
    if run_started_ms is not None:
        cols.append("lastRunAt")
        vals.append("FROM_UNIXTIME(:started / 1000)")
        params["started"] = run_started_ms
        sets.append("lastRunAt = new.lastRunAt")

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


def clear_previous_flags(
    db: Session,
    task_id: str,
    gig_id: str | None,
    property_name: str,
    validation_codes: tuple[str, ...] | list[str],
) -> None:
    """Re-run hygiene: before a fresh ai_analysis run, drop everything the
    LAST run of this propertyName flagged on the task, so the new result
    starts from a clean slate instead of stale flags surviving a run that
    comes back clean.

    Two things get cleared:

      1. TaskValidationReason rows for `validation_codes` (every code this
         propertyName's evaluator can raise -- see validation_flags.
         FLAG_CODES). Done through the backend's `clearReasons` mode, never
         a direct DELETE: the backend owns those rows and the Tasks.
         isAnswerValid/isWarned/taskValidation flags they drive, and
         recomputes them from what remains in the same transaction. Only
         codes the task actually carries right now are sent (a read-only
         lookup first), so a task that was never flagged costs no API call.

      2. TaskActionResults.manualProcess on this propertyName's row, back
         to 0. UPDATE only -- never inserts: there is deliberately no
         pending/running placeholder row (see the module docstring), so a
         first run with no row yet simply touches nothing.

    Scope note: TaskValidationReason's key is (taskId, reasonId), so a
    bundled propertyName (several item_types sharing one row, each
    dispatched as its own /analyze call) clears the task's reasons as a
    whole, not per item_type. That's fine because a bundle always re-runs
    all its pieces together; each piece then re-raises its own flags.

    Failures here are logged and swallowed, same as raise_validation_reasons:
    a clear that didn't go through must never stop the analysis itself.
    """
    reset_manual_process(db, task_id, property_name)

    if not validation_codes:
        return
    if not gig_id:
        logger.warning(
            "task=%s has no gigId, cannot clear validation reasons %s",
            task_id, list(validation_codes),
        )
        return

    rows = db.execute(
        text(
            "SELECT tvr.reasonId, vr.validationCode"
            " FROM TaskValidationReason tvr"
            " JOIN ValidationReason vr ON vr.reasonId = tvr.reasonId"
            " WHERE tvr.taskId = :t AND vr.validationCode IN :codes"
        ).bindparams(bindparam("codes", expanding=True)),
        {"t": task_id, "codes": list(validation_codes)},
    ).all()
    if not rows:
        return

    reason_ids = [r[0] for r in rows]
    try:
        clear_validation_reasons(gig_id, task_id, reason_ids)
        logger.info(
            "task=%s cleared previous %s flags before re-run: %s",
            task_id, property_name, [r[1] for r in rows],
        )
    except ValidationReasonApiError:
        logger.exception(
            "failed to clear previous validation reasons task=%s gig=%s codes=%s",
            task_id, gig_id, [r[1] for r in rows],
        )


def reset_manual_process(db: Session, task_id: str, property_name: str) -> None:
    """manualProcess back to 0 on this task's existing ai_analysis row for
    `property_name` (any itemType). UPDATE only; no row, nothing happens."""
    db.execute(
        text(
            "UPDATE TaskActionResults SET manualProcess = 0"
            " WHERE taskId = :t AND actionName = :a AND propertyName = :p"
            " AND manualProcess IS NOT NULL AND manualProcess <> 0"
        ),
        {"t": task_id, "a": ACTION_NAME, "p": property_name},
    )
    db.commit()


def fetch_bundle_responses(
    db: Session, task_id: str, item_type: str, property_name: str
) -> dict:
    """The `responses` map already merged into a bundled propertyName's
    row (item_type -> {response, durationMs, imageUrl}), or {} when the
    row doesn't exist yet / holds no bundle. Lets a bundle piece compute
    manualProcess from EVERY piece's answer rather than only its own."""
    raw = db.execute(
        text(
            "SELECT resultMetadata FROM TaskActionResults"
            " WHERE taskId = :t AND actionName = :a AND itemType = :i AND propertyName = :p"
        ),
        {"t": task_id, "a": ACTION_NAME, "i": item_type, "p": property_name},
    ).scalar()
    if not raw:
        return {}
    if isinstance(raw, (bytes, str)):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return {}
    responses = raw.get("responses") if isinstance(raw, dict) else None
    return responses if isinstance(responses, dict) else {}
