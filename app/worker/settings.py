"""Worker config, validated at startup rather than read ad hoc.

Deliberately NOT app.core.settings: that one requires DB_URL, JWT_SECRET and
the service key because it configures the FastAPI service. This worker talks to
gogig-detections over HTTP and never touches a database, so requiring a DB_URL
on the laptop would be asking for a credential it must not have.
"""
from __future__ import annotations

import socket

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ---- gogig-detections ---------------------------------------------------
    detections_base_url: str = Field(alias="DETECTIONS_BASE_URL")
    # The key gogig-detections accepts as X-API-Key (its own SERVICE_API_KEY).
    detections_api_key: str = Field(alias="DETECTIONS_API_KEY")
    # Separate from the model timeout: these two calls are small and should
    # fail fast, so a dead endpoint does not look like a slow model.
    http_timeout_seconds: int = Field(default=60, alias="WORKER_HTTP_TIMEOUT_SECONDS", gt=0)

    # ---- what to ask for ----------------------------------------------------
    # The endpoint caps this at 10 and rejects anything outside 1..10.
    batch_size: int = Field(default=10, alias="WORKER_BATCH_SIZE", ge=1, le=10)
    window_days: int = Field(default=7, alias="WORKER_WINDOW_DAYS", ge=1, le=30)

    # ---- the loop -----------------------------------------------------------
    poll_interval_seconds: float = Field(
        default=30.0, alias="WORKER_POLL_INTERVAL_SECONDS", gt=0)
    # An empty queue backs off to this, so an idle laptop is not hammering the
    # API every 30s all night. Resets the moment work shows up.
    idle_max_interval_seconds: float = Field(
        default=300.0, alias="WORKER_IDLE_MAX_INTERVAL_SECONDS", gt=0)

    # ---- ollama -------------------------------------------------------------
    ollama_base_url: str = Field(default="http://127.0.0.1:11434", alias="OLLAMA_BASE_URL")
    ollama_model: str = Field(default="qwen3-vl:30b", alias="OLLAMA_MODEL")
    # Generous on purpose. A 30B MoE does not fit an 8GB card, so most of it is
    # offloaded to system RAM and one image can take minutes. A short timeout
    # here just turns slow answers into failed rows.
    ollama_timeout_seconds: int = Field(
        default=900, alias="OLLAMA_TIMEOUT_SECONDS", gt=0)
    # Keeps the model resident between calls. Reloading ~17GB of weights per
    # call would cost far more than the inference itself.
    ollama_keep_alive: str = Field(default="30m", alias="OLLAMA_KEEP_ALIVE")
    # 0 so the same photo gives the same verdict — these answers drive
    # compliance flags, and a reviewer re-running one expects it to agree.
    ollama_temperature: float = Field(default=0.0, alias="OLLAMA_TEMPERATURE", ge=0)
    ollama_num_ctx: int | None = Field(default=None, alias="OLLAMA_NUM_CTX")

    image_download_timeout_seconds: int = Field(
        default=30, alias="IMAGE_DOWNLOAD_TIMEOUT_SECONDS", gt=0)
    # Longest edge the model is sent, in pixels. These are full-resolution phone
    # photos (3-4000px), and llama.cpp tiles a large image into many patches, so
    # peak VRAM scales with resolution AND with how many images are in the call.
    # Three untyped photos at full size is what OOMs an 8GB card. 1024 is ample
    # for "is the brand visible / is the paint faded". 0 disables resizing.
    image_max_edge: int = Field(default=1024, alias="WORKER_IMAGE_MAX_EDGE", ge=0)
    image_jpeg_quality: int = Field(
        default=85, alias="WORKER_IMAGE_JPEG_QUALITY", ge=1, le=95)
    # On an out-of-memory error, retry the call with fewer images rather than
    # giving up. See runner.run_call.
    oom_retry: bool = Field(default=True, alias="WORKER_OOM_RETRY")

    # ---- logging ------------------------------------------------------------
    # Where the log file goes. Relative paths are relative to wherever the
    # worker was started. Set it empty to log to the console only.
    log_file: str = Field(default="logs/worker.log", alias="WORKER_LOG_FILE")
    log_level: str = Field(default="INFO", alias="WORKER_LOG_LEVEL")
    # Rotating rather than append-forever: at DEBUG the model's own answers are
    # logged, and a worker left running for weeks would otherwise fill the disk
    # the model needs for its weights. 10MB x 5 = 50MB ceiling.
    log_max_bytes: int = Field(default=10 * 1024 * 1024, alias="WORKER_LOG_MAX_BYTES", gt=0)
    log_backup_count: int = Field(default=5, alias="WORKER_LOG_BACKUP_COUNT", ge=0)

    # ---- stopping -----------------------------------------------------------
    # Create this file and the worker finishes the analysis in hand, then exits.
    # Windows has no SIGTERM — Stop-ScheduledTask calls TerminateProcess, which
    # does not run Python signal handlers — so a file is the only way to ask a
    # scheduled task to stop cleanly rather than killing it mid-model-call.
    # Delete it to let the worker start again. Empty disables the check.
    stop_file: str = Field(default="logs/STOP", alias="WORKER_STOP_FILE")

    # ---- alerting -----------------------------------------------------------
    # Same env var as gogig-detections and the FastAPI service, on purpose: one
    # shared secret under one name, and all three services' alerts land in the
    # same channel. Unset = alerting silently no-ops.
    slack_webhook_url: str | None = Field(
        default=None, alias="UNHANDLED_SLACK_WEBHOOK_URL")
    # Consecutive failures before the first alert. One failed poll on flaky
    # home wifi is not worth a notification; three in a row is.
    alert_after_failures: int = Field(
        default=3, alias="WORKER_ALERT_AFTER_FAILURES", ge=1)
    # Then at most one alert per kind per this long, so a weekend-long outage
    # is a handful of messages rather than thousands.
    alert_cooldown_minutes: int = Field(
        default=60, alias="WORKER_ALERT_COOLDOWN_MINUTES", ge=1)

    # ---- identity / safety --------------------------------------------------
    # default_factory only fires when the key is ABSENT, so `WORKER_NAME=` in a
    # .env (easy to leave behind when copying .env.example) would otherwise make
    # this the empty string — logged and posted to /results as ''.
    worker_name: str = Field(default_factory=socket.gethostname, alias="WORKER_NAME")
    # Run the model but post nothing back, for a first run against real tasks.
    dry_run: bool = Field(default=False, alias="WORKER_DRY_RUN")

    @field_validator("detections_base_url")
    @classmethod
    def _strip_trailing_slash(cls, v: str) -> str:
        v = v.rstrip("/")
        if not v.startswith(("http://", "https://")):
            raise ValueError("DETECTIONS_BASE_URL must start with http:// or https://")
        return v

    @field_validator("worker_name")
    @classmethod
    def _name_or_hostname(cls, v: str) -> str:
        return v.strip() or socket.gethostname()

    @field_validator("log_level")
    @classmethod
    def _known_level(cls, v: str) -> str:
        import logging as _logging

        if not isinstance(_logging.getLevelName(v.upper()), int):
            raise ValueError(
                f"WORKER_LOG_LEVEL={v!r} is not a level name"
                " (DEBUG/INFO/WARNING/ERROR)")
        return v.upper()

    @field_validator("ollama_base_url")
    @classmethod
    def _ollama_url(cls, v: str) -> str:
        return v.rstrip("/")


settings = WorkerSettings()
