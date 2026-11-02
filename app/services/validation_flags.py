"""Derives manualProcess + TaskValidationReason flags from a parsed
ai_analysis response, keyed by propertyName -- only wallPaintingAnalysis
has an evaluator today (see gogig-detections' ai_analysis_jobs.py's
_wall_branding_prompt for the JSON shape this reads); a propertyName with
no evaluator here raises nothing. Add another propertyName's entry to
FLAG_EVALUATORS the same way to extend this.

Three flags, each mapping to something a reviewer would act on
differently -- wrong campaign ran vs. right campaign in a bad spot vs.
workmanship/uncertain. Catalog codes (renamed from the original
wallPainting*Issue spelling -- these three strings must always match the
live ValidationReason.validationCode rows exactly):

  brandComplianceIssue -- target brand missing, wrong, or unreadable
  roadVisibilityIssue  -- poor real-world visibility/placement/obstruction
  paintingQualityIssue -- poor/incomplete paint job, or the model couldn't
                           confidently verify compliance at all

raise_validation_reasons() resolves each of these against the catalog and
POSTs them to gogig-api-nestjs, which applies GigDetails.validationConfig's
severity (error/warn/info) and updates Tasks.taskValidation accordingly --
a code with no entry in validationConfig is skipped server-side, not here.
"""
from __future__ import annotations

from typing import Callable

FlagEvaluator = Callable[[dict], list[str]]

WALL_PAINTING_ANALYSIS = "wallPaintingAnalysis"


def _wall_painting_flags(response: dict) -> list[str]:
    if not isinstance(response, dict):
        return []

    flags: list[str] = []

    if (
        response.get("brand_present") is False
        or response.get("brand_correct") is False
        or response.get("brand_visible") is False
    ):
        flags.append("brandComplianceIssue")

    if (
        response.get("highway_visibility") in ("poor", "not_determinable")
        or response.get("placement") in ("incorrect", "not_determinable")
        or response.get("obstruction_affects_visibility") is True
    ):
        flags.append("roadVisibilityIssue")

    if response.get("obstruction_present") is True:
        flags.append("obstructionPresent")

    if response.get('garbage_accumulation') is True:
        flags.append('garbageNearBranding')

    if (
        response.get("painting_quality") in ("poor", "incomplete")
        or response.get("overall_result") in ("fail", "uncertain")
    ):
        flags.append("paintingQualityIssue")

    return flags


FLAG_EVALUATORS: dict[str, FlagEvaluator] = {
    WALL_PAINTING_ANALYSIS: _wall_painting_flags,
}

# Every validationCode an evaluator can raise, per propertyName. This is
# what a re-run CLEARS before it starts (see task_action_results.
# clear_previous_flags): a task's stale ai_analysis reasons from the last
# run must not survive a fresh run that comes back clean. Keep in sync with
# the codes each evaluator above appends -- a code missing here would never
# be cleared on re-run.
FLAG_CODES: dict[str, tuple[str, ...]] = {
    WALL_PAINTING_ANALYSIS: (
        "brandComplianceIssue",
        "roadVisibilityIssue",
        "obstructionPresent",
        "paintingQualityIssue",
    ),
}


def flag_codes_for(property_name: str) -> tuple[str, ...]:
    """All validationCodes this propertyName's evaluator could ever raise
    (so a re-run knows what to clear), or () when it has no evaluator."""
    return FLAG_CODES.get(property_name, ())


def has_evaluator(property_name: str) -> bool:
    """Whether this propertyName has a flag evaluator at all -- distinct
    from evaluate_flags() returning [], which also happens when an
    evaluator ran and found nothing wrong. Callers use this to decide
    whether to touch manualProcess at all (only for propertyNames with an
    evaluator) vs. leaving it untouched for everything else."""
    return property_name in FLAG_EVALUATORS


def evaluate_flags(property_name: str, response) -> list[str]:
    """The validationCodes to raise for this propertyName's parsed
    response, or [] when it has no evaluator (every propertyName besides
    wallPaintingAnalysis today) or the response isn't a dict (e.g. Claude
    didn't return valid JSON -- parse_response() falls back to the raw
    text string in that case, which no evaluator can read fields off of)."""
    evaluator = FLAG_EVALUATORS.get(property_name)
    if evaluator is None:
        return []
    return evaluator(response)
