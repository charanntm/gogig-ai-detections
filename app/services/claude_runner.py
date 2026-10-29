"""Downloads a request's images and runs them past headless Claude Code.

`claude -p` can only Read local files, not URLs, so every image is fetched
into its own temp dir first; that dir is passed via `--add-dir` since it's
outside the service's own cwd. `--allowedTools Read` plus
`--permission-mode bypassPermissions` keeps this to a pure read-and-answer
call with no interactive permission prompt to hang on (nothing is listening
to answer one) and no ability to edit/run anything on the box.

Which `claude` binary actually gets invoked is not fixed: app/services/
claude_accounts.py picks an ordered list of candidate binaries (different
Claude Code accounts) from the Actions table, so multiple accounts can be
rotated through without a redeploy. If the active account's call fails, the
next one in that list is tried automatically, and each failure posts a
Slack alert (app/services/slack_alert.py) so a dead/rate-limited account
gets noticed even when a fallback papers over it for the caller.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.core.db import new_session
from app.core.settings import settings
from app.services.claude_accounts import list_claude_account_binaries
from app.services.slack_alert import send_alert

logger = logging.getLogger("claude_runner")

# A `~/.bashrc` PATH export (where the account wrapper scripts -- e.g.
# devjit_claude, chaithanya_claude -- typically live, in ~/.local/bin) only
# applies to interactive shells. A systemd/supervisor/docker-launched
# service process never sources .bashrc, so its inherited PATH can lack
# that directory even though the same binary resolves fine from a terminal.
# Explicitly add the common locations so account binaries are found
# regardless of how this service itself was started.
_EXTRA_BIN_DIRS = [
    str(Path.home() / ".local" / "bin"),
    "/usr/local/bin",
]


def _subprocess_env() -> dict:
    env = os.environ.copy()
    current_path = env.get("PATH", "")
    env["PATH"] = os.pathsep.join(_EXTRA_BIN_DIRS + ([current_path] if current_path else []))
    return env


class ClaudeRunError(Exception):
    def __init__(self, error_type: str, message: str):
        super().__init__(message)
        self.error_type = error_type


@dataclass
class ClaudeResult:
    response: str
    duration_ms: int | None
    raw: dict


def _download_images(image_urls: list[str], dest_dir: Path) -> list[Path]:
    paths: list[Path] = []
    with httpx.Client(timeout=settings.image_download_timeout_seconds, follow_redirects=True) as client:
        for index, url in enumerate(image_urls):
            try:
                resp = client.get(url)
                resp.raise_for_status()
            except httpx.HTTPError as e:
                raise ClaudeRunError(
                    "image_download_failed", f"Failed to download image {index} ({url}): {e}"
                ) from e

            suffix = Path(url.split("?", 1)[0]).suffix or ".jpg"
            dest = dest_dir / f"image_{index}{suffix}"
            dest.write_bytes(resp.content)
            paths.append(dest)
    return paths


def _build_prompt(prompt: str, image_paths: list[Path]) -> str:
    if not image_paths:
        return prompt
    listed = "\n".join(f"- {p}" for p in image_paths)
    return f"{prompt}\n\nImages to analyze (read each with the Read tool):\n{listed}"


def _run_once(claude_bin: str, full_prompt: str, run_dir: Path, image_paths: list[Path]) -> ClaudeResult:
    """One subprocess call against one specific claude binary/account."""
    cmd = [
        claude_bin,
        "-p",
        full_prompt,
        "--output-format",
        "json",
        "--permission-mode",
        "bypassPermissions",
        "--allowedTools",
        "Read",
    ]
    if image_paths:
        cmd += ["--add-dir", str(run_dir)]
    if settings.claude_model:
        cmd += ["--model", settings.claude_model]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=settings.claude_timeout_seconds,
            check=False,
            env=_subprocess_env(),
        )
    except subprocess.TimeoutExpired as e:
        raise ClaudeRunError(
            "timeout", f"claude did not finish within {settings.claude_timeout_seconds}s"
        ) from e
    except FileNotFoundError as e:
        raise ClaudeRunError(
            "claude_bin_not_found", f"'{claude_bin}' is not on PATH: {e}"
        ) from e

    # claude exits 1 even on a well-formed `is_error: true` JSON result
    # (e.g. "Not logged in"), so the real reason lives on stdout — parse
    # it before trusting the exit code at all. Only a genuinely empty or
    # non-JSON stdout (crash before producing output) falls back to the
    # bare exit-code/stderr error below.
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        if proc.returncode != 0:
            raise ClaudeRunError(
                "claude_exit_nonzero",
                f"claude exited {proc.returncode}: {(proc.stderr or proc.stdout)[:2000]}",
            ) from e
        raise ClaudeRunError(
            "invalid_json_output", f"Could not parse claude's output: {e}"
        ) from e

    if payload.get("is_error"):
        raise ClaudeRunError(
            "claude_reported_error", str(payload.get("result") or payload)
        )

    return ClaudeResult(
        response=payload.get("result", ""),
        duration_ms=payload.get("duration_ms"),
        raw={**payload, "claudeAccount": claude_bin},
    )


def run_claude(prompt: str, image_urls: list[str]) -> ClaudeResult:
    run_dir = Path(tempfile.gettempdir()) / "gogig-ai-detections" / uuid.uuid4().hex
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        image_paths = _download_images(image_urls, run_dir)
        full_prompt = _build_prompt(prompt, image_paths)

        db = new_session()
        try:
            candidates = list_claude_account_binaries(db)
        finally:
            db.close()

        last_error: ClaudeRunError | None = None
        for i, claude_bin in enumerate(candidates):
            try:
                return _run_once(claude_bin, full_prompt, run_dir, image_paths)
            except ClaudeRunError as e:
                last_error = e
                remaining = candidates[i + 1:]
                logger.warning(
                    "Claude account '%s' failed (%s): %s -- %s",
                    claude_bin, e.error_type, e,
                    f"falling back to {remaining}" if remaining else "no more accounts to try",
                )
                send_alert(
                    "claude_runner",
                    f"Claude account '{claude_bin}' failed: {e}",
                    errorType=e.error_type,
                    account=claude_bin,
                    fallbackAccounts=", ".join(remaining) or "none",
                )

        # Every candidate failed -- last_error is always set here since
        # candidates is never empty (list_claude_account_binaries falls back
        # to [settings.claude_bin] at minimum).
        raise last_error
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)
