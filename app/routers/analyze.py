"""POST /analyze: fire-and-forget Claude analysis of a task's images + a
free-form prompt, with the result written to TaskActionResults.resultMetadata
under the `ai_analysis` action (see app/services/task_action_results.py
and app/services/claude_runner.py for the two halves of this).
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.auth import require_permission
from app.core.db import get_db, new_session
from app.schemas import AnalyzeAccepted, AnalyzeRequest
from app.services.claude_runner import ClaudeRunError, run_claude
from app.services.qwen_runner import run_qwen
from app.services.response_parser import parse_response
from app.services.task_action_results import fetch_task_gig_id, task_exists, upsert_result

logger = logging.getLogger("analyze_router")

router = APIRouter()

ANALYZE_PERMISSION = "ai:analyze"


def _process_analysis(
    task_id: str, item_type: str, prompt: str, image_urls: list[str], gig_id: str | None
) -> None:
    """Writes exactly once, with a terminal status — no pending/running
    placeholder row. success: propertyResult="analysed", resultMetadata
    holds the actual response. no_result/failed: propertyResult stays NULL."""
    db = new_session()
    try:
        try:
            result = run_claude(prompt, image_urls)
        except ClaudeRunError as e:
            upsert_result(
                db,
                task_id,
                item_type,
                status="failed",
                property_result=None,
                error_type=e.error_type,
                error_text=str(e)[:255],
                gig_id=gig_id,
            )
            return
        except Exception as e:  # noqa: BLE001 - must still land a terminal status
            logger.exception("task=%s unexpected error during claude analysis", task_id)
            upsert_result(
                db,
                task_id,
                item_type,
                status="failed",
                property_result=None,
                error_type=type(e).__name__,
                error_text=str(e)[:255],
                gig_id=gig_id,
            )
            return

        if not result.response or not result.response.strip():
            upsert_result(
                db,
                task_id,
                item_type,
                status="no_result",
                property_result=None,
                reason="empty_response",
                duration_ms=result.duration_ms,
                gig_id=gig_id,
            )
            return

        upsert_result(
            db,
            task_id,
            item_type,
            status="success",
            property_result="analysed",
            result_metadata={
                "response": parse_response(result.response),
                "durationMs": result.duration_ms,
                "imageUrls": image_urls,
            },
            replace_metadata=True,
            duration_ms=result.duration_ms,
            gig_id=gig_id,
        )
    finally:
        db.close()


@router.post(
    "/analyze",
    response_model=AnalyzeAccepted,
    status_code=202,
    dependencies=[Depends(require_permission(ANALYZE_PERMISSION))],
)
def analyze(req: AnalyzeRequest, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    if not task_exists(db, req.taskId):
        raise HTTPException(
            status_code=404, detail=f"Task {req.taskId} not found")
    gig_id = fetch_task_gig_id(db, req.taskId)

    background_tasks.add_task(
        _process_analysis,
        req.taskId,
        req.itemType,
        req.prompt,
        [str(u) for u in req.imageUrls],
        gig_id,
    )

    return AnalyzeAccepted(taskId=req.taskId, itemType=req.itemType)
