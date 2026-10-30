"""Env-var config, validated at startup instead of read ad hoc with
os.environ.get() — a missing/malformed required var now fails fast on
import, rather than surfacing as a confusing error the first time a request
touches it.
"""
from __future__ import annotations

from sqlalchemy.engine import make_url
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Required — no default, so startup fails immediately without it rather
    # than failing later, confusingly, on the first DB call.
    db_url: str = Field(alias="DB_URL")
    db_pool_size: int = Field(default=10, alias="DB_POOL_SIZE", gt=0)
    db_max_overflow: int = Field(default=20, alias="DB_MAX_OVERFLOW", ge=0)

    # Headless `claude` CLI invocation. claude_bin is the last-resort
    # fallback when the Actions-table account selector (see
    # app/services/claude_accounts.py) has nothing configured or the DB is
    # unreachable -- normal operation picks the binary per-call from there.
    claude_bin: str = Field(default="claude", alias="CLAUDE_BIN")
    claude_timeout_seconds: int = Field(
        default=300, alias="CLAUDE_TIMEOUT_SECONDS", gt=0)
    claude_model: str | None = Field(default=None, alias="CLAUDE_MODEL")

    # Best-effort Slack alert on a Claude account failure (app/services/
    # slack_alert.py) -- matches gogig-detections' UNHANDLED_SLACK_WEBHOOK_URL
    # so an alert from either service posts to the same channel/shape. Unset
    # = alerting silently no-ops, same as that sibling implementation.
    slack_webhook_url: str | None = Field(
        default=None, alias="UNHANDLED_SLACK_WEBHOOK_URL")

    # Local Qwen3-VL inference (app/services/qwen_runner.py) -- not wired
    # into /analyze yet, these only take effect once something calls
    # run_qwen(). qwen_device left unset lets transformers' device_map="auto"
    # pick the GPU if present, else falls back to CPU.
    qwen_model: str = Field(
        default="Qwen/Qwen3-VL-2B-Instruct", alias="QWEN_MODEL")
    qwen_max_new_tokens: int = Field(
        default=512, alias="QWEN_MAX_NEW_TOKENS", gt=0)
    qwen_device: str | None = Field(default=None, alias="QWEN_DEVICE")

    # Where this service downloads a request's images before handing their
    # local paths to `claude -p` (the CLI can only Read local files, not URLs).
    analysis_tmp_dir: str = Field(
        default="/tmp/gogig-ai-detections", alias="ANALYSIS_TMP_DIR")
    image_download_timeout_seconds: int = Field(
        default=30, alias="IMAGE_DOWNLOAD_TIMEOUT_SECONDS", gt=0
    )

    # Client for gogig-api-nestjs POST /applyTaskValidationReasonsAndFlagging
    # (app/services/validation_reason_api.py) -- the backend, not this
    # service, owns TaskValidationReason rows and the Tasks.isAnswerValid/
    # isWarned/taskValidation flags they drive (it applies GigDetails.
    # validationConfig's severity rules in one place). Same shared secret
    # gogig-detections' own validation_reason_api.py uses to call the same
    # endpoint -- GOGIG_API_SERVICE_KEY is deliberately not
    # GOGIG_AI_SERVICE_API_KEY above: that one is the key THIS service
    # accepts; this one is sent the other way, to the main backend.
    gogig_api_base_url: str | None = Field(default=None, alias="GOGIG_API_BASE_URL")
    gogig_api_service_key: str | None = Field(default=None, alias="GOGIG_API_SERVICE_KEY")

    # Auth — mirrors gogig-detections' app/auth.py: a static service key
    # (full access, no permission check) or a JWT whose `permissions` claim
    # must contain the route's required permission. Both required: a request
    # with neither fails closed rather than this service serving openly.
    service_api_key: str = Field(alias="GOGIG_AI_SERVICE_API_KEY")
    jwt_secret: str = Field(alias="JWT_SECRET")
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    jwt_issuer: str | None = Field(default=None, alias="JWT_ISSUER")
    jwt_audience: str | None = Field(default=None, alias="JWT_AUDIENCE")
    jwt_require_exp: bool = Field(default=True, alias="JWT_REQUIRE_EXP")

    @field_validator("db_url")
    @classmethod
    def _db_url_must_parse(cls, v: str) -> str:
        try:
            make_url(v)
        except Exception as e:
            raise ValueError(
                f"DB_URL is not a valid SQLAlchemy URL: {e}") from e
        return v


settings = Settings()

# The fixed TaskActionResults identity for this endpoint's writes — a
# business constant, not something an env var should override. A row in the
# `Actions` table (name=ACTION_NAME) must exist first — see
# docs/ai-analysis-action.sql, handed to whoever runs DB migrations.
ACTION_NAME = "ai_analysis"
PROPERTY_NAME = "aiAnalysis"
NO_IMAGE_TYPE = "no_image_type"
