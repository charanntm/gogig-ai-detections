"""Writes this service's one action (`ai_analysis`) into TaskActionResults,
mirroring gogig-detections' app/task_action_results.py _upsert: same
INSERT ... ON DUPLICATE KEY UPDATE shape, same (taskId, itemType, propertyName)
unique key (uxUnit — actionName is a plain FK'd column, not part of the key
itself; different actions stay disambiguated because each has its own fixed
propertyName), same JSON_MERGE_PATCH-by-default resultMetadata. Only this one
action/propertyName is ever written here, so there is no PROPERTY_NAME map or
action parameter to thread through.
"""
from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.settings import ACTION_NAME, PROPERTY_NAME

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
    status: str | None = UNSET,
    property_result: str | None = UNSET,
    reason: str | None = UNSET,
    result_metadata: dict | None = None,
    replace_metadata: bool = False,
    error_type: str | None = None,
    error_text: str | None = None,
    duration_ms: int | None = None,
    gig_id: str | None = None,
) -> None:
    """Only the fields actually passed are written — pass `reason=None`
    explicitly to clear a stale value, or leave it out to not touch it."""
    fields: dict = {}
    if status is not UNSET:
        fields["status"] = status
    if property_result is not UNSET:
        fields["propertyResult"] = property_result
    if reason is not UNSET:
        fields["reason"] = reason
    if result_metadata:
        fields["resultMetadata"] = result_metadata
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
        "p": PROPERTY_NAME,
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
