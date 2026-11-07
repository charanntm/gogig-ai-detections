"""One prompt plus its images past the local model, via Ollama.

Same shape as app/services/claude_runner.run_claude and qwen_runner.run_qwen —
(prompt, images) in, text + duration out, one exception type for everything
that can go wrong — so this is a drop-in third backend rather than a new
contract.

Ollama's /api/chat is used rather than /api/generate because multimodal input
belongs on a message (`images` alongside `content`), and because `stream:false`
gives one JSON body with the timings already in it.

Nothing here parses the answer or judges it. gogig-detections does that, so a
model that returns prose instead of JSON still gets its text stored verbatim
for a human to look at.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

from app.worker.settings import settings

logger = logging.getLogger("worker.ollama")

CHAT_PATH = "/api/chat"
TAGS_PATH = "/api/tags"


class OllamaError(Exception):
    """error_type is written to TaskActionResults.errorType verbatim, so these
    strings are part of what an operator reads off a failed row."""

    def __init__(self, error_type: str, message: str):
        super().__init__(message)
        self.error_type = error_type


@dataclass
class ModelResult:
    response: str
    duration_ms: int | None
    raw: dict


def check_available() -> str:
    """Confirm Ollama is up and the configured model is pulled, at startup
    rather than on the first task — a typo in OLLAMA_MODEL would otherwise
    surface as every row failing one by one.

    Returns a human-readable line for the startup log.
    """
    url = f"{settings.ollama_base_url}{TAGS_PATH}"
    try:
        with httpx.Client(timeout=15) as client:
            response = client.get(url)
            response.raise_for_status()
    except httpx.HTTPError as e:
        raise OllamaError("ollama_unreachable", f"{url} unreachable: {e}") from e

    names = [m.get("name", "") for m in response.json().get("models", [])]
    # Ollama reports "qwen3-vl:30b"; a config naming it without the tag still
    # matches, since ":latest" is implicit there.
    wanted = settings.ollama_model
    if not any(n == wanted or n.split(":", 1)[0] == wanted.split(":", 1)[0] for n in names):
        raise OllamaError(
            "model_not_pulled",
            f"{wanted!r} is not available on {settings.ollama_base_url}."
            f" Pulled models: {names or 'none'}. Run: ollama pull {wanted}",
        )
    return f"{settings.ollama_base_url} · {wanted} (pulled: {', '.join(names)})"


def _options() -> dict:
    options: dict = {"temperature": settings.ollama_temperature}
    # Truthiness on purpose, not `is not None`: an unset OLLAMA_NUM_CTX arrives
    # as 0 from a `.env` line left at its placeholder, and sending num_ctx=0
    # would be a worse context window than letting the model use its own.
    if settings.ollama_num_ctx:
        options["num_ctx"] = settings.ollama_num_ctx
    return options


def run(prompt: str, images_b64: list[str]) -> ModelResult:
    """Ask the model one question about these images.

    Raises OllamaError for anything that stops an answer coming back; the
    caller turns that into the failure it posts for this call.
    """
    url = f"{settings.ollama_base_url}{CHAT_PATH}"
    payload = {
        "model": settings.ollama_model,
        "messages": [{"role": "user", "content": prompt, "images": images_b64}],
        "stream": False,
        "keep_alive": settings.ollama_keep_alive,
        "options": _options(),
    }

    started = time.monotonic()
    try:
        with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
            response = client.post(url, json=payload)
    except httpx.TimeoutException as e:
        raise OllamaError(
            "ollama_timeout",
            f"no answer within {settings.ollama_timeout_seconds}s — a 30B model"
            f" offloaded to system RAM can exceed this; raise"
            f" OLLAMA_TIMEOUT_SECONDS or use a smaller model ({e})",
        ) from e
    except httpx.HTTPError as e:
        raise OllamaError("ollama_unreachable", f"{url} unreachable: {e}") from e

    elapsed_ms = int((time.monotonic() - started) * 1000)

    if response.status_code >= 300:
        raise OllamaError("ollama_http_error",
                          f"{url} returned {response.status_code}: {response.text[:300]}")
    try:
        body = response.json()
    except ValueError as e:
        raise OllamaError("ollama_bad_response",
                          f"response was not JSON: {response.text[:300]}") from e

    if body.get("error"):
        raise OllamaError("ollama_error", str(body["error"])[:300])

    text = (body.get("message") or {}).get("content") or ""
    # Ollama's own total_duration is nanoseconds and covers only the generate
    # call; the wall clock here includes the request, which is what a reviewer
    # comparing rows actually experienced.
    logger.info("model answered in %dms (%d char(s))", elapsed_ms, len(text))
    return ModelResult(response=text, duration_ms=elapsed_ms, raw=body)
