"""Local Qwen3-VL inference, as a drop-in alternative to claude_runner.run_claude.

Same job as claude_runner.py (download a request's images, run a prompt +
those images past a model, return the text), but the model runs in-process
via transformers instead of shelling out to the `claude` CLI. Returns the
same ClaudeResult / raises the same ClaudeRunError as claude_runner, so
callers don't need to care which backend answered.

Not wired into the /analyze flow -- app/routers/analyze.py still imports
run_claude from claude_runner.py. This module exists so the flow can be
switched to run_qwen later by changing that one import, without touching
anything else (request handling, response parsing, DB writes all stay the
same because the return type is identical).

Requires the optional "qwen" dependency group (torch, transformers, pillow,
accelerate) -- see pyproject.toml. Install with:
    uv sync --extra qwen
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from app.core.settings import settings
from app.services.claude_runner import ClaudeResult, ClaudeRunError, _download_images

logger = logging.getLogger("qwen_runner")

# Loaded lazily on first call and kept warm for the life of the process --
# loading the checkpoint is far more expensive than a forward pass, and this
# runs in-process (unlike run_claude's per-call subprocess), so there is no
# equivalent of the CLI's own startup cost to amortize per request.
_bundle: dict | None = None
_bundle_lock = threading.Lock()


def _load_bundle() -> dict:
    global _bundle
    if _bundle is not None:
        return _bundle

    with _bundle_lock:
        if _bundle is not None:  # re-check: another thread may have built it first
            return _bundle

        try:
            import torch
            from transformers import AutoProcessor, Qwen3VLForConditionalGeneration
        except ImportError as e:
            raise ClaudeRunError(
                "qwen_dependencies_missing",
                f"torch/transformers not installed: {e}. Run `uv sync --extra qwen`.",
            ) from e

        model_name = settings.qwen_model
        print(f"[qwen_runner] loading model {model_name} (device={settings.qwen_device or 'auto'}) ...")
        logger.info("Loading Qwen model: %s", model_name)
        try:
            # device_map="auto" lets accelerate shard the model across
            # whatever memory it finds, which on a small/CPU-only box means
            # some layers land on the placeholder "meta" device instead of
            # real memory -- generate() then crashes mixing real and meta
            # tensors. Pinning an explicit single device (QWEN_DEVICE=cpu
            # here) skips that sharding path entirely. low_cpu_mem_usage
            # avoids holding a second full copy of the weights in RAM while
            # loading, which matters more on a box this size than on a GPU
            # host with headroom to spare.
            model = Qwen3VLForConditionalGeneration.from_pretrained(
                model_name,
                torch_dtype="auto",
                device_map=settings.qwen_device or "auto",
                low_cpu_mem_usage=True,
            )
            processor = AutoProcessor.from_pretrained(model_name)
        except Exception as e:
            raise ClaudeRunError(
                "qwen_model_load_failed", f"Failed to load {model_name}: {e}"
            ) from e

        print(f"[qwen_runner] model loaded on: {model.device}")
        logger.info("Qwen model loaded on: %s", model.device)
        _bundle = {"model": model, "processor": processor, "torch": torch, "model_name": model_name}
        return _bundle


def _build_messages(prompt: str, image_paths: list[Path], PILImage) -> list[dict]:
    content = []
    for p in image_paths:
        content.append({"type": "image", "image": PILImage.open(p).convert("RGB")})
    content.append({"type": "text", "text": prompt})
    return [{"role": "user", "content": content}]


def run_qwen(prompt: str, image_urls: list[str]) -> ClaudeResult:
    """Same contract as claude_runner.run_claude: downloads image_urls, runs
    prompt + images through Qwen3-VL, returns a ClaudeResult (or raises
    ClaudeRunError). Swap-in replacement -- not currently called anywhere."""
    import tempfile
    import uuid

    try:
        from PIL import Image as PILImage
    except ImportError as e:
        raise ClaudeRunError(
            "qwen_dependencies_missing", f"Pillow not installed: {e}. Run `uv sync --extra qwen`."
        ) from e

    print(f"[qwen_runner] run_qwen called  images={len(image_urls)}")
    bundle = _load_bundle()
    model, processor, torch = bundle["model"], bundle["processor"], bundle["torch"]

    run_dir = Path(tempfile.gettempdir()) / "gogig-ai-detections-qwen" / uuid.uuid4().hex
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        print(f"[qwen_runner] downloading {len(image_urls)} image(s) to {run_dir} ...")
        image_paths = _download_images(image_urls, run_dir)
        print(f"[qwen_runner] downloaded {len(image_paths)} image(s)")
        messages = _build_messages(prompt, image_paths, PILImage)

        try:
            print("[qwen_runner] building model inputs (apply_chat_template) ...")
            inputs = processor.apply_chat_template(
                messages,
                tokenize=True,
                add_generation_prompt=True,
                return_dict=True,
                return_tensors="pt",
            ).to(model.device)

            print(f"[qwen_runner] generating (max_new_tokens={settings.qwen_max_new_tokens}) ...")
            start = time.perf_counter()
            with torch.inference_mode():
                generated_ids = model.generate(
                    **inputs,
                    max_new_tokens=settings.qwen_max_new_tokens,
                    do_sample=False,
                )
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            print(f"[qwen_runner] generate() done in {elapsed_ms}ms")

            generated_ids = generated_ids[:, inputs["input_ids"].shape[1]:]
            response = processor.batch_decode(generated_ids, skip_special_tokens=True)[0].strip()
            print(f"[qwen_runner] decoded response ({len(response)} chars)")
        except Exception as e:
            print(f"[qwen_runner] inference failed: {e}")
            raise ClaudeRunError("qwen_inference_failed", f"Qwen generation failed: {e}") from e

        return ClaudeResult(
            response=response,
            duration_ms=elapsed_ms,
            raw={
                "model": bundle["model_name"],
                "image_count": len(image_paths),
                "max_new_tokens": settings.qwen_max_new_tokens,
            },
        )
    finally:
        import shutil

        shutil.rmtree(run_dir, ignore_errors=True)
