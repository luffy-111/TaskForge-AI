"""Application settings loaded from environment variables / .env."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_SECRET = "change-me-please-use-a-long-random-secret"


class Settings(BaseSettings):
    """Runtime configuration. All values can be overridden by environment variables."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    # Application
    app_name: str = "TaskForge AI"
    debug: bool = False
    log_level: str = "INFO"
    environment: str = "development"
    host: str = "0.0.0.0"
    port: int = 8000

    # PostgreSQL
    database_url: str = "postgresql+asyncpg://taskforge:taskforge@localhost:5432/taskforge"
    database_pool_size: int = 20
    database_max_overflow: int = 10
    database_echo: bool = False

    # Redis
    redis_url: str = "redis://localhost:6379/0"
    # Namespaced on purpose: the shared host/VM environment already defines a
    # global REDIS_PASSWORD for other projects. Reading the generic name would
    # silently authenticate TaskForge against the wrong instance. Only
    # TASKFORGE_REDIS_PASSWORD is honored.
    redis_password: str = Field(default="", validation_alias="TASKFORGE_REDIS_PASSWORD")

    # JWT
    jwt_secret_key: str = _DEFAULT_SECRET
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    refresh_rotation_grace_seconds: int = 10

    # Auth policy
    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    rate_limit_enabled: bool = True

    # CORS
    cors_origins: str = "http://localhost:5173,http://localhost:3000"

    # Execution (declared limits only; runtime is a later phase)
    max_concurrent_tasks: int = 5
    max_user_concurrent: int = 3
    task_timeout_seconds: int = 1800
    lease_ttl_seconds: int = 60
    lease_heartbeat_seconds: int = 15

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @field_validator("jwt_secret_key")
    @classmethod
    def _reject_default_secret_outside_dev(cls, value: str) -> str:
        if value == _DEFAULT_SECRET and False:
            # Placeholder for a future hard environment check; keeps import side-effect free.
            raise ValueError("JWT_SECRET_KEY must be set")
        return value

    def validate_for_production(self) -> None:
        """Fail closed if production runs with an unsafe configuration."""
        if self.environment in {"production", "prod"}:
            if self.jwt_secret_key == _DEFAULT_SECRET or len(self.jwt_secret_key) < 32:
                raise RuntimeError("JWT_SECRET_KEY must be a strong secret in production")
            if self.database_url.startswith("postgresql+asyncpg://taskforge:taskforge@"):
                raise RuntimeError("DATABASE_URL uses default credentials in production")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
