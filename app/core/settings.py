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


    db_url: str = Field(alias="DB_URL")
    db_pool_size: int = Field(default=10, alias="DB_POOL_SIZE", gt=0)
    db_max_overflow: int = Field(default=20, alias="DB_MAX_OVERFLOW", ge=0)

    claude_bin: str = Field(default="claude", alias="CLAUDE_BIN")
    claude_timeout_seconds: int = Field(
        default=300, alias="CLAUDE_TIMEOUT_SECONDS", gt=0)
    claude_model: str | None = Field(default=None, alias="CLAUDE_MODEL")

    max_concurrent_analyses: int = Field(
        default=3, alias="MAX_CONCURRENT_ANALYSES", gt=0)


    slack_webhook_url: str | None = Field(
        default=None, alias="UNHANDLED_SLACK_WEBHOOK_URL")
    qwen_model: str = Field(
        default="Qwen/Qwen3-VL-2B-Instruct", alias="QWEN_MODEL")
    qwen_max_new_tokens: int = Field(
        default=512, alias="QWEN_MAX_NEW_TOKENS", gt=0)
    qwen_device: str | None = Field(default=None, alias="QWEN_DEVICE")

    analysis_tmp_dir: str = Field(
        default="/tmp/gogig-ai-detections", alias="ANALYSIS_TMP_DIR")
    image_download_timeout_seconds: int = Field(
        default=30, alias="IMAGE_DOWNLOAD_TIMEOUT_SECONDS", gt=0
    )

    gogig_api_base_url: str | None = Field(default=None, alias="GOGIG_API_BASE_URL")
    gogig_api_service_key: str | None = Field(default=None, alias="GOGIG_API_SERVICE_KEY")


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


ACTION_NAME = "ai_analysis"
PROPERTY_NAME = "aiAnalysis"
NO_IMAGE_TYPE = "no_image_type"
