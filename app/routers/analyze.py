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
from app.services.task_action_results import (
    fetch_task_gig_id,
    raise_validation_reasons,
    task_exists,
    upsert_result,
)
from app.services.validation_flags import evaluate_flags, has_evaluator

logger = logging.getLogger("analyze_router")

router = APIRouter()

ANALYZE_PERMISSION = "ai:analyze"


def _process_analysis(
    task_id: str, item_type: str, prompt: str, image_urls: list[str], gig_id: str | None,
    property_name: str, item_types: list[str],
) -> None:
    """Writes exactly once per call, with a terminal status — no
    pending/running placeholder row. success: propertyResult="analysed".
    no_result/failed: propertyResult stays NULL.

    property_name: which TaskActionResults.propertyName this result belongs
    under (findLeads, wallPaintingAnalysis, ... or the default "aiAnalysis")
    — part of the row's unique key alongside itemType, so a task with
    several analyses configured gets a separate row per analysis instead of
    colliding on one.

    item_types: non-empty only when this call is one piece of a propertyName
    that bundles several item_types (see gogig-detections' actions.py,
    which dispatches one /analyze call PER item_type in that case, all
    sharing the same itemType="multiple_image_type"/propertyName so they
    land on the SAME row). Each piece gets its OWN distinct Claude response
    — not one combined answer — merged (not replaced) into
    resultMetadata.responses[item_type] so sibling calls accumulate instead
    of clobbering each other; see the MULTIPLE_ITEM_TYPE branch below.
    Empty item_types is the ordinary single-image case, unchanged from
    before: one flat `response` key, replace_metadata=True."""
    db = new_session()
    is_bundle_piece = len(item_types) == 1
    response_key = item_types[0] if is_bundle_piece else None

    try:
        try:
            result = run_claude(prompt, image_urls)
        except ClaudeRunError as e:
            upsert_result(
                db,
                task_id,
                item_type,
                property_name=property_name,
                status="failed",
                property_result=None,
                error_type=e.error_type,
                error_text=(f"[{response_key}] {e}" if response_key else str(e))[:255],
                gig_id=gig_id,
            )
            return
        except Exception as e:  # noqa: BLE001 - must still land a terminal status
            logger.exception("task=%s unexpected error during claude analysis", task_id)
            upsert_result(
                db,
                task_id,
                item_type,
                property_name=property_name,
                status="failed",
                property_result=None,
                error_type=type(e).__name__,
                error_text=(f"[{response_key}] {e}" if response_key else str(e))[:255],
                gig_id=gig_id,
            )
            return

        if not result.response or not result.response.strip():
            upsert_result(
                db,
                task_id,
                item_type,
                property_name=property_name,
                status="no_result",
                property_result=None,
                reason="empty_response",
                duration_ms=result.duration_ms,
                gig_id=gig_id,
            )
            return

        parsed_response = parse_response(result.response)

        # The flag evaluator sees THIS call's own response -- for a bundle
        # piece, that's one image's answer, not a combined one, so flags
        # (and the validationCode they raise) are specific to that photo.
        flags = evaluate_flags(property_name, parsed_response)

        if is_bundle_piece:
            result_metadata = {
                "responses": {
                    response_key: {
                        "response": parsed_response,
                        "durationMs": result.duration_ms,
                        "imageUrl": image_urls[0] if image_urls else None,
                    }
                }
            }
            # Only ever SET manualProcess=1 here, never reset to 0: a clean
            # result for one photo in the bundle must not un-flag a sibling
            # photo's earlier issue on the same row.
            manual_process = 1 if (flags and has_evaluator(property_name)) else None
        else:
            result_metadata = {
                "response": parsed_response,
                "durationMs": result.duration_ms,
                "imageUrls": image_urls,
            }
            # Only propertyNames with a flag evaluator (wallPaintingAnalysis
            # today — see validation_flags.py) get manualProcess touched at
            # all; every other property's manualProcess is left alone.
            manual_process = (1 if flags else 0) if has_evaluator(property_name) else None

        upsert_result(
            db,
            task_id,
            item_type,
            property_name=property_name,
            status="success",
            property_result="analysed",
            result_metadata=result_metadata,
            replace_metadata=not is_bundle_piece,
            duration_ms=result.duration_ms,
            gig_id=gig_id,
            manual_process=manual_process,
        )

        if flags:
            raise_validation_reasons(
                db, task_id, gig_id, response_key or item_type, "ai_analysis", flags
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
        req.propertyName,
        req.itemTypes,
    )

    return AnalyzeAccepted(taskId=req.taskId, itemType=req.itemType)
