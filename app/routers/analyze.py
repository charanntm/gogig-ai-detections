"""POST /analyze: fire-and-forget Claude analysis of a task's images + a
free-form prompt, with the result written to TaskActionResults.resultMetadata
under the `ai_analysis` action (see app/services/task_action_results.py
and app/services/claude_runner.py for the two halves of this).
"""
from __future__ import annotations

import contextlib
import logging
import time

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.auth import require_permission
from app.core.db import get_db, new_session
from app.schemas import AnalyzeAccepted, AnalyzeRequest, JobsResponse
from app.services.claude_runner import ClaudeRunError, run_claude
from app.services.concurrency import analysis_slots
from app.services.job_registry import registry
from app.services.qwen_runner import run_qwen
from app.services.response_parser import parse_response
from app.services.task_action_results import (
    clear_previous_flags,
    fetch_bundle_responses,
    fetch_task_gig_id,
    raise_validation_reasons,
    task_exists,
    upsert_result,
)
from app.services.validation_flags import evaluate_flags, flag_codes_for, has_evaluator

logger = logging.getLogger("analyze_router")

router = APIRouter()

ANALYZE_PERMISSION = "ai:analyze"


@contextlib.contextmanager
def _short_session():

    db = new_session()
    try:
        yield db
    finally:
        db.close()


def _process_analysis(
    task_id: str, item_type: str, prompt: str, image_urls: list[str], gig_id: str | None,
    property_name: str, item_types: list[str], job_id: str,
) -> None:
    is_bundle_piece = len(item_types) == 1
    response_key = item_types[0] if is_bundle_piece else None
    outcome = "failed"
    error_type: str | None = None
    error_text: str | None = None


    with analysis_slots:
        registry.mark_running(job_id)

        run_started_ms = int(time.time() * 1000)

        try:
            if has_evaluator(property_name):
                with _short_session() as db:
                    clear_previous_flags(
                        db, task_id, gig_id, property_name, flag_codes_for(property_name)
                    )

            try:
                result = run_claude(prompt, image_urls)
            except ClaudeRunError as e:
                error_type, error_text = e.error_type, str(e)[:255]
                with _short_session() as db:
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
                        count_attempt=True,
                        run_started_ms=run_started_ms,
                    )
                return
            except Exception as e:  # noqa: BLE001 - must still land a terminal status
                logger.exception("task=%s unexpected error during claude analysis", task_id)
                error_type, error_text = type(e).__name__, str(e)[:255]
                with _short_session() as db:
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
                        count_attempt=True,
                        run_started_ms=run_started_ms,
                    )
                return

            if not result.response or not result.response.strip():
                outcome = "no_result"
                with _short_session() as db:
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
                        count_attempt=True,
                        run_started_ms=run_started_ms,
                    )
                return

            parsed_response = parse_response(result.response)

            flags = evaluate_flags(property_name, parsed_response)

            with _short_session() as db:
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
                    # manualProcess is decided from EVERY piece's answer on the
                    # shared row (the siblings already merged in + this one), not
                    # just this photo's: a clean result here must not un-flag a
                    # sibling photo's issue, and -- since clear_previous_flags()
                    # reset it to 0 before this run -- a bundle whose pieces all
                    # come back clean does end up un-flagged.
                    if has_evaluator(property_name):
                        merged = fetch_bundle_responses(db, task_id, item_type, property_name)
                        merged[response_key] = {"response": parsed_response}
                        manual_process = 1 if any(
                            evaluate_flags(property_name, piece.get("response"))
                            for piece in merged.values()
                            if isinstance(piece, dict)
                        ) else 0
                    else:
                        manual_process = None
                else:
                    result_metadata = {
                        "response": parsed_response,
                        "durationMs": result.duration_ms,
                        "imageUrls": image_urls,
                    }
                    # 2+ item_types means every one of their photos was sent
                    # to Claude TOGETHER, in this one call (see schemas.py's
                    # AnalyzeRequest.itemTypes) -- pair each image with the
                    # item_type it came from (same order), so a reviewer can
                    # tell which photos fed this one combined answer. Only
                    # when the caller's two lists actually line up; a caller
                    # that got them out of sync still gets its result
                    # written (never silently dropped), just without the
                    # pairing -- logged so the mismatch doesn't go unnoticed.
                    if len(item_types) >= 2:
                        if len(item_types) == len(image_urls):
                            result_metadata["itemTypes"] = item_types
                        else:
                            logger.warning(
                                "task=%s itemTypes length (%d) != imageUrls length (%d),"
                                " writing resultMetadata without the itemType/imageUrl pairing",
                                task_id, len(item_types), len(image_urls),
                            )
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
                    count_attempt=True,
                    run_started_ms=run_started_ms,
                )

                outcome = "success"

                if flags:
                    raise_validation_reasons(
                        db, task_id, gig_id, response_key or item_type, "ai_analysis", flags
                    )
        except Exception as e:  # noqa: BLE001 - keep the registry honest even if the DB write blew up
            logger.exception("task=%s error after claude analysis", task_id)
            outcome, error_type, error_text = "failed", type(e).__name__, str(e)[:255]
            raise
        finally:
            registry.mark_finished(job_id, outcome, error_type, error_text)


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

    job_id = registry.add(
        req.taskId, req.itemType, req.propertyName, req.itemTypes, len(req.imageUrls)
    )
    background_tasks.add_task(
        _process_analysis,
        req.taskId,
        req.itemType,
        req.prompt,
        [str(u) for u in req.imageUrls],
        gig_id,
        req.propertyName,
        req.itemTypes,
        job_id,
    )

    return AnalyzeAccepted(taskId=req.taskId, itemType=req.itemType, jobId=job_id)


@router.get(
    "/analyze/jobs",
    response_model=JobsResponse,
    dependencies=[Depends(require_permission(ANALYZE_PERMISSION))],
)
def list_jobs(
    taskId: str | None = Query(default=None, description="Only jobs for this task"),
    includeFinished: bool = Query(
        default=False,
        description="Also return recently finished jobs (kept ~15 min after completion)",
    ),
):
    """What the background runner is working on right now.

    In-memory and per-process: reflects the jobs accepted by THIS uvicorn
    worker since it started (see app/services/job_registry.py). The
    durable record of an analysis is still its TaskActionResults row."""
    jobs = registry.list(task_id=taskId, include_finished=includeFinished)
    return JobsResponse(
        queued=sum(1 for j in jobs if j["state"] == "queued"),
        running=sum(1 for j in jobs if j["state"] == "running"),
        finished=sum(1 for j in jobs if j["state"] == "finished"),
        jobs=jobs,
    )


@router.get(
    "/analyze/jobs/{taskId}",
    response_model=JobsResponse,
    dependencies=[Depends(require_permission(ANALYZE_PERMISSION))],
)
def list_jobs_for_task(taskId: str, includeFinished: bool = Query(default=True)):
    """Same as /analyze/jobs?taskId=..., defaulting to include finished jobs
    since the usual question here is "did my task's analysis run yet?"."""
    jobs = registry.list(task_id=taskId, include_finished=includeFinished)
    return JobsResponse(
        queued=sum(1 for j in jobs if j["state"] == "queued"),
        running=sum(1 for j in jobs if j["state"] == "running"),
        finished=sum(1 for j in jobs if j["state"] == "finished"),
        jobs=jobs,
    )
