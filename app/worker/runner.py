"""Runs one task's analyses and posts the answers back.

A failure is never raised out of here. Every call either produces an answer or
an {errorType, errorText}, and both are posted, because gogig-detections' row
is the only record either way: a run that crashed silently would leave the row
`awaiting_ai` with nothing to show for the time it cost.
"""
from __future__ import annotations

import logging

from app.worker import alerting, detections_api, images, ollama_runner
from app.worker.detections_api import Analysis, DetectionsApiError, Task
from app.worker.settings import settings

logger = logging.getLogger("worker.runner")


def run_call(prompt: str, call) -> dict:
    """One call -> one entry for the results payload.

    Two separate failure points, kept distinct so a row says which one it was:
    fetching the images (the URL expired, S3 is unreachable) and the model
    itself (not pulled, out of memory, took too long).
    """
    try:
        encoded = images.fetch_b64(call.image_urls)
    except images.ImageFetchError as e:
        # Not alerted on: an expired or missing photo URL is a data problem
        # with one task, and it lands on that task's row where a reviewer sees
        # it. It says nothing about the worker's health.
        logger.warning("call=%s image fetch failed: %s", call.call_key, e)
        return {"callKey": call.call_key, "errorType": images.ImageFetchError.error_type,
                "errorText": str(e)[:2000]}

    # On an out-of-memory error, halve the images and try again rather than
    # giving up: one photo's verdict is worth far more than a failed row, and
    # peak VRAM scales with how many images are in one call. Halving (3 -> 1,
    # 4 -> 2 -> 1) gets there in a couple of steps instead of one at a time.
    urls = list(call.image_urls)
    sent_urls, sent = urls, encoded
    hit_oom = False

    while True:
        try:
            result = ollama_runner.run(prompt, sent)
            break
        except ollama_runner.OllamaError as e:
            # Alerted on even when the retry below succeeds: a box that keeps
            # running out of memory is something somebody has to decide about,
            # and a degraded answer must not hide it.
            logger.warning("call=%s model failed (%s): %s",
                           call.call_key, e.error_type, e)
            alerting.failure("ollama", str(e), Reason=e.error_type,
                             Model=settings.ollama_model, Images=len(sent))
            if e.out_of_memory and settings.oom_retry and len(sent) > 1:
                hit_oom = True
                keep = len(sent) // 2
                logger.warning("call=%s retrying with %d of %d image(s) after an"
                               " out-of-memory error", call.call_key, keep, len(urls))
                sent, sent_urls = sent[:keep], sent_urls[:keep]
                continue
            return {"callKey": call.call_key, "errorType": e.error_type,
                    "errorText": str(e)[:2000]}
        except Exception as e:  # noqa: BLE001 — must still report something
            logger.exception("call=%s unexpected model error", call.call_key)
            return {"callKey": call.call_key, "errorType": type(e).__name__,
                    "errorText": str(e)[:2000]}

    answer = {"callKey": call.call_key, "response": result.response,
              "durationMs": result.duration_ms}
    if len(sent_urls) < len(urls):
        # The row must not claim this answer judged photos the model never saw.
        # results.py takes resultMetadata.imageUrls from the plan unless the
        # worker says otherwise, which is what this does.
        logger.warning("call=%s answered from %d of %d image(s)",
                       call.call_key, len(sent_urls), len(urls))
        answer["usedImageUrls"] = sent_urls
    elif not hit_oom:
        # Only a clean, undegraded call clears the alert streak.
        alerting.recovery("ollama")
    return answer


def run_analysis(task: Task, analysis: Analysis) -> dict | None:
    """Every call of one propertyName, then one POST carrying all of them.

    All the calls go in a single request on purpose — gogig-detections clears
    the previous run's flags once per request and decides manualProcess from
    every photo under the propertyName, so posting them one at a time would let
    a clean photo un-flag an issue a sibling photo just raised.

    Returns the server's summary, or None when the post itself failed (the row
    stays `awaiting_ai` and the work comes back round on a later poll).
    """
    if not analysis.calls:
        logger.warning("task=%s %s has no calls, nothing to run",
                       task.task_id, analysis.property_name)
        return None

    logger.info("task=%s %s: %d call(s)%s", task.task_id, analysis.property_name,
                len(analysis.calls), " (combined)" if analysis.combined_call else "")
    if analysis.missing_item_types:
        logger.info("task=%s %s: no photo for %s", task.task_id,
                    analysis.property_name, list(analysis.missing_item_types))

    answers = [run_call(analysis.prompt, call) for call in analysis.calls]

    if settings.dry_run:
        for answer in answers:
            preview = (answer.get("response") or
                       f"{answer.get('errorType')}: {answer.get('errorText')}")
            logger.info("[dry-run] task=%s %s call=%s -> %s", task.task_id,
                        analysis.property_name, answer["callKey"],
                        preview[:300].replace("\n", " "))
        return None

    try:
        outcome = detections_api.post_result(
            task.task_id, analysis.property_name, answers)
    except DetectionsApiError as e:
        # Deliberately not retried here: the row is still awaiting_ai, so the
        # next poll picks it up again. Retrying in place would re-run the model.
        logger.error("task=%s %s: could not post the result (%s) — the row stays"
                     " awaiting_ai and will come back round", task.task_id,
                     analysis.property_name, e)
        # Worse than a failed fetch: the model run already happened, so this is
        # wasted work that will be paid for again on the next poll.
        alerting.failure("detections API", f"could not post a result: {e}",
                         Task=task.task_id, PropertyName=analysis.property_name)
        return None

    logger.info("task=%s %s -> %s%s", task.task_id, analysis.property_name,
                outcome.get("status"),
                f" flags={outcome['flags']}" if outcome.get("flags") else "")
    if outcome.get("warning"):
        logger.warning("task=%s %s: %s", task.task_id, analysis.property_name,
                       outcome["warning"])
    if outcome.get("ignoredCallKeys"):
        logger.warning("task=%s %s: server ignored callKeys %s", task.task_id,
                       analysis.property_name, outcome["ignoredCallKeys"])
    return outcome


def run_task(task: Task) -> int:
    """Every analysis on one task. Returns how many were written.

    One propertyName failing does not stop the others: they are independent
    checks on the same photos, and a partly analysed task is worth more than
    none of it.
    """
    written = 0
    for analysis in task.analyses:
        try:
            if run_analysis(task, analysis) is not None:
                written += 1
        except Exception:  # noqa: BLE001 — one propertyName must not kill the task
            logger.exception("task=%s %s crashed",
                             task.task_id, analysis.property_name)
    return written
