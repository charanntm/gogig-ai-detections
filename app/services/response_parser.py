"""Extracts structured JSON out of Claude's raw text response.

Job-type prompts that ask for "ONLY valid JSON" (see gogig-detections'
ai_analysis_jobs.py) still often get it back wrapped in a ```json fence —
that's Claude's own markdown habit, not something the prompt controls. This
strips the fence and parses it, so resultMetadata.response holds the actual
object (queryable JSON fields) instead of a big string blob. Falls back to
the raw text unchanged whenever it isn't valid JSON, so nothing is ever
silently dropped.
"""
from __future__ import annotations

import json
import re

_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL)


def parse_response(text: str) -> dict | list | str:
    """Best-effort: parsed JSON (object/array) if the text is JSON, optionally
    wrapped in a ```json ... ``` fence; otherwise the original text untouched."""
    candidate = text.strip()
    match = _FENCE_RE.match(candidate)
    if match:
        candidate = match.group(1).strip()

    try:
        return json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        return text
