"""Fetches an image URL, shrinks it, and base64-encodes it for the model.

Ollama's /api/chat takes images as bare base64 in the message's `images` list —
no data: prefix and no local file path — so nothing here touches the disk.

Why it resizes
--------------
It did not, originally, on the reasoning that llama.cpp's vision encoder scales
the image itself. That was wrong in practice: it tiles a large image into many
patches, so peak VRAM scales with resolution as well as with how many images
are in one call. Full-resolution phone photos (3–4000px) three at a time is
exactly what produces

    cudaMalloc failed: out of memory
    ggml_gallocr_reserve_n_impl: failed to allocate CUDA0 buffer

on an 8GB card. Capping the longest edge at WORKER_IMAGE_MAX_EDGE cuts that
dramatically and costs very little for the judgments these prompts make — "is
the brand recognizable", "is the paint faded", "is the vehicle wrecked" — none
of which need 12 megapixels.

Pillow is optional at runtime: if it is missing the image is sent unresized
rather than the task failing, with one warning saying what that costs.
"""
from __future__ import annotations

import base64
import io
import logging

import httpx

from app.worker.settings import settings

logger = logging.getLogger("worker.images")

_warned_no_pillow = False


class ImageFetchError(Exception):
    """One image could not be fetched. error_type lands on the row verbatim."""

    error_type = "image_download_failed"


def _shrink(raw: bytes, label: str) -> bytes:
    """`raw` scaled so its longest edge is at most settings.image_max_edge.

    Returns the original bytes unchanged when resizing is off, Pillow is
    missing, the image is already small enough, or anything goes wrong — a
    photo that cannot be shrunk is still worth analysing, and the model call
    is where the real failure would show up anyway.
    """
    global _warned_no_pillow

    limit = settings.image_max_edge
    if not limit:
        return raw

    try:
        from PIL import Image
    except ImportError:
        if not _warned_no_pillow:
            _warned_no_pillow = True
            logger.warning(
                "Pillow is not installed, so images go to the model at full"
                " resolution — expect out-of-memory errors on a small GPU."
                " Install it: uv sync (it is a base dependency)")
        return raw

    try:
        with Image.open(io.BytesIO(raw)) as img:
            width, height = img.size
            if max(width, height) <= limit:
                logger.debug("%s already %dx%d, left alone", label, width, height)
                return raw

            img.thumbnail((limit, limit), Image.LANCZOS)
            # JPEG has no alpha, and these are photographs; a mode Pillow
            # cannot write as JPEG (RGBA, P) would otherwise raise here.
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=settings.image_jpeg_quality,
                     optimize=True)
            shrunk = out.getvalue()
    except Exception as e:  # noqa: BLE001 — never fail a task over a resize
        logger.warning("%s could not be resized (%s), sending it as-is", label, e)
        return raw

    logger.info("%s %dx%d -> %dx%d, %s -> %s",
                label, width, height, *img.size,
                _kb(len(raw)), _kb(len(shrunk)))
    return shrunk


def _kb(n: int) -> str:
    return f"{n / 1024:.0f}KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f}MB"


def fetch_b64(image_urls: tuple[str, ...] | list[str]) -> list[str]:
    """Base64 for each URL, in order, each shrunk to the configured size.

    Raises on the first one that fails: an analysis missing one of its photos
    is not the same question, so a partial set must not be sent to the model as
    if it were complete.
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
            raw = _shrink(response.content, f"image {index}")
            encoded.append(base64.b64encode(raw).decode("ascii"))
    logger.debug("prepared %d image(s), %d bytes of base64",
                 len(encoded), sum(len(e) for e in encoded))
    return encoded
