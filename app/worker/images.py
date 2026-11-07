"""Fetches an image URL and base64-encodes it for the model.

Ollama's /api/chat takes images as bare base64 in the message's `images` list —
no data: prefix, and no local file path (unlike the Claude CLI flow, which had
to write them to a temp dir because `claude -p` can only Read local files). So
nothing touches the disk here.

No resizing: llama.cpp's vision encoder scales the image to the projector's
input size itself, and doing it here would mean carrying Pillow for no gain.
"""
from __future__ import annotations

import base64
import logging

import httpx

from app.worker.settings import settings

logger = logging.getLogger("worker.images")


class ImageFetchError(Exception):
    """One image could not be fetched. error_type lands on the row verbatim."""

    error_type = "image_download_failed"


def fetch_b64(image_urls: tuple[str, ...] | list[str]) -> list[str]:
    """Base64 for each URL, in order. Raises on the first one that fails —
    an analysis missing one of its photos is not the same question, so a
    partial set must not be sent to the model as if it were complete.
    """
    encoded: list[str] = []
    with httpx.Client(timeout=settings.image_download_timeout_seconds,
                      follow_redirects=True) as client:
        for index, url in enumerate(image_urls):
            try:
                response = client.get(url)
                response.raise_for_status()
            except httpx.HTTPError as e:
                raise ImageFetchError(f"image {index} ({url}): {e}") from e
            if not response.content:
                raise ImageFetchError(f"image {index} ({url}) was empty")
            encoded.append(base64.b64encode(response.content).decode("ascii"))
    logger.debug("fetched %d image(s), %d bytes of base64",
                 len(encoded), sum(len(e) for e in encoded))
    return encoded
