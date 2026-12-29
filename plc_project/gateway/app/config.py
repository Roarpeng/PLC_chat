"""Gateway settings via pydantic-settings."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_JWT_SECRET = "dev-insecure-change-me-32chars!!"
_DEFAULT_DEV_API_KEY = "ros_ak_dev_change_me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = Field(default="dev", alias="ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    database_url: str | None = Field(default=None, alias="DATABASE_URL")
    redis_url: str | None = Field(default=None, alias="REDIS_URL")

    jwt_secret: str = Field(default=_DEFAULT_JWT_SECRET, alias="JWT_SECRET")
    jwt_ttl_seconds: int = Field(default=1800, alias="JWT_TTL_SECONDS")
    refresh_ttl_seconds: int = Field(default=604800, alias="REFRESH_TTL_SECONDS")
    # 开发默认放行 Vite(5173)；生产请用 CORS_ORIGINS 环境变量收紧
    cors_origins: str = Field(
        default=(
            "http://localhost:5173,http://127.0.0.1:5173,"
            "http://localhost:3000,http://127.0.0.1:3000"
        ),
        alias="CORS_ORIGINS",
    )
    cookie_secure: bool = Field(default=False, alias="COOKIE_SECURE")
    auth_api_keys_enabled: bool = Field(default=True, alias="AUTH_API_KEYS_ENABLED")
    require_auth: bool = Field(default=False, alias="REQUIRE_AUTH")
    dev_api_key: str = Field(default=_DEFAULT_DEV_API_KEY, alias="DEV_API_KEY")

    runtime_base_url: str | None = Field(default=None, alias="RUNTIME_BASE_URL")
    litellm_base_url: str | None = Field(default=None, alias="LITELLM_BASE_URL")
    litellm_master_key: str | None = Field(default=None, alias="LITELLM_MASTER_KEY")
    litellm_default_model: str = Field(default="default", alias="LITELLM_DEFAULT_MODEL")

    qdrant_url: str | None = Field(default=None, alias="QDRANT_URL")
    neo4j_uri: str | None = Field(default=None, alias="NEO4J_URI")
    minio_endpoint: str | None = Field(default=None, alias="MINIO_ENDPOINT")

    public_api_base: str = Field(default="http://localhost:8000", alias="PUBLIC_API_BASE")
    public_ws_base: str = Field(default="ws://localhost:8000", alias="PUBLIC_WS_BASE")

    # openControl feature (path sandbox + upload limits)
    plc_path_allowlist: str = Field(
        default="",
        alias="PLC_PATH_ALLOWLIST",
        description="Semicolon-separated absolute roots allowed for path ingest",
    )
    plc_work_dir: str | None = Field(default=None, alias="PLC_WORK_DIR")
    plc_upload_max_mb: int = Field(default=200, alias="PLC_UPLOAD_MAX_MB")
    allow_legacy_ai_codegen: bool = Field(
        default=False,
        alias="RESEARCHOS_ALLOW_LEGACY_AI_CODEGEN",
        description="Whether legacy AI direct-SCL endpoints (/canvas/chat-ops, /canvas/fix-loop) are allowed",
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_dev(self) -> bool:
        return self.env.lower() in {"dev", "development", "local", "test"}

    @model_validator(mode="after")
    def _reject_default_secrets_in_non_dev(self) -> "Settings":
        if not self.is_dev:
            if self.jwt_secret == _DEFAULT_JWT_SECRET or not self.jwt_secret.strip():
                raise ValueError("Non-dev environment must override default JWT_SECRET")
            if self.dev_api_key == _DEFAULT_DEV_API_KEY or not self.dev_api_key.strip():
                raise ValueError("Non-dev environment must override default DEV_API_KEY")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
