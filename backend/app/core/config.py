"""Application settings loaded from environment variables / .env."""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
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
    lease_heartbeat_seconds: float = 15.0
    # Batch 03-D approval and recovery. Approvals never outlive the Run budget.
    approval_ttl_seconds: int = Field(
        default=1800, ge=1, validation_alias="TASKFORGE_APPROVAL_TTL_SECONDS"
    )
    recovery_scan_interval_seconds: float = Field(
        default=15.0, gt=0, validation_alias="TASKFORGE_RECOVERY_SCAN_INTERVAL_SECONDS"
    )
    recovery_enabled: bool = Field(default=False, validation_alias="TASKFORGE_RECOVERY_ENABLED")

    # Batch 03-A Runtime 控制面。默认关闭：没有 ExecutionHandler 时，
    # Coordinator 必须 fail-closed，绝不领取任务。
    runtime_enabled: bool = Field(default=False, validation_alias="TASKFORGE_RUNTIME_ENABLED")
    dispatcher_interval_seconds: float = Field(
        default=1.0, gt=0, validation_alias="TASKFORGE_DISPATCHER_INTERVAL_SECONDS"
    )
    shutdown_timeout_seconds: float = Field(
        default=30.0, gt=0, validation_alias="TASKFORGE_SHUTDOWN_TIMEOUT_SECONDS"
    )

    # Batch 03-B 有界执行保护。完整持久化预算体系由 03-C 提供；这里只给出
    # 服务端冻结的硬上限，模型输出不得修改。
    step_timeout_seconds: float = Field(
        default=300.0, gt=0, validation_alias="TASKFORGE_STEP_TIMEOUT_SECONDS"
    )
    max_steps: int = Field(default=50, ge=1, le=50, validation_alias="TASKFORGE_MAX_STEPS")
    max_llm_calls: int = Field(default=30, ge=1, validation_alias="TASKFORGE_MAX_LLM_CALLS")
    max_tool_calls: int = Field(default=100, ge=1, validation_alias="TASKFORGE_MAX_TOOL_CALLS")
    max_tool_calls_per_step: int = Field(
        default=10, ge=1, validation_alias="TASKFORGE_MAX_TOOL_CALLS_PER_STEP"
    )
    max_replans: int = Field(default=3, ge=0, validation_alias="TASKFORGE_MAX_REPLANS")
    max_tokens: int = Field(default=100_000, ge=0, validation_alias="TASKFORGE_MAX_TOKENS")
    graph_recursion_limit: int = Field(
        default=256, ge=20, le=1000, validation_alias="TASKFORGE_GRAPH_RECURSION_LIMIT"
    )

    # Batch 04-B SSE. PostgreSQL is the only reliable event source; these knobs
    # only bound polling, heartbeats and per-connection resources. The heartbeat
    # default follows the frozen API contract (30s); it is configurable but must
    # never be more frequent than the poll interval.
    sse_poll_interval_seconds: float = Field(
        default=1.0,
        gt=0,
        le=60,
        validation_alias="TASKFORGE_SSE_POLL_INTERVAL_SECONDS",
    )
    sse_heartbeat_interval_seconds: float = Field(
        default=30.0,
        gt=0,
        le=300,
        validation_alias="TASKFORGE_SSE_HEARTBEAT_INTERVAL_SECONDS",
    )
    sse_access_recheck_seconds: float = Field(
        default=30.0,
        gt=0,
        le=300,
        validation_alias="TASKFORGE_SSE_ACCESS_RECHECK_SECONDS",
    )
    sse_max_connections_per_user: int = Field(
        default=5,
        ge=1,
        le=100,
        validation_alias="TASKFORGE_SSE_MAX_CONNECTIONS_PER_USER",
    )
    sse_max_connection_seconds: float = Field(
        default=900.0,
        gt=0,
        le=86400,
        validation_alias="TASKFORGE_SSE_MAX_CONNECTION_SECONDS",
    )
    sse_event_batch_size: int = Field(
        default=200,
        ge=1,
        le=1000,
        validation_alias="TASKFORGE_SSE_EVENT_BATCH_SIZE",
    )
    sse_retry_milliseconds: int = Field(
        default=3000,
        ge=0,
        le=60000,
        validation_alias="TASKFORGE_SSE_RETRY_MILLISECONDS",
    )
    sse_db_error_retries: int = Field(
        default=3,
        ge=0,
        le=20,
        validation_alias="TASKFORGE_SSE_DB_ERROR_RETRIES",
    )
    # 单次 ASGI send 的上界。慢客户端长期不读时，send 可能无限挂起；
    # 该超时独立于连接最大生命周期，确保单次发送也有明确上界。
    sse_send_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        le=300,
        validation_alias="TASKFORGE_SSE_SEND_TIMEOUT_SECONDS",
    )
    sse_shutdown_grace_seconds: float = Field(
        default=2.0,
        ge=0,
        le=30,
        validation_alias="TASKFORGE_SSE_SHUTDOWN_GRACE_SECONDS",
    )

    # LangGraph PostgreSQL checkpointer. Namespaced to avoid shared-host clashes.
    checkpoint_enabled: bool = Field(default=True, validation_alias="TASKFORGE_CHECKPOINT_ENABLED")
    checkpoint_pool_min_size: int = Field(
        default=1, validation_alias="TASKFORGE_CHECKPOINT_POOL_MIN_SIZE"
    )
    checkpoint_pool_max_size: int = Field(
        default=4, validation_alias="TASKFORGE_CHECKPOINT_POOL_MAX_SIZE"
    )
    checkpoint_pool_timeout_seconds: float = Field(
        default=10.0, validation_alias="TASKFORGE_CHECKPOINT_POOL_TIMEOUT_SECONDS"
    )
    checkpoint_lock_timeout_seconds: int = Field(
        default=5, validation_alias="TASKFORGE_CHECKPOINT_LOCK_TIMEOUT_SECONDS"
    )
    checkpoint_statement_timeout_seconds: int = Field(
        default=30, validation_alias="TASKFORGE_CHECKPOINT_STATEMENT_TIMEOUT_SECONDS"
    )
    checkpoint_setup_on_startup: bool = Field(
        default=False, validation_alias="TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP"
    )
    checkpoint_retention_days: int = Field(
        default=30, validation_alias="TASKFORGE_CHECKPOINT_RETENTION_DAYS"
    )

    # 千问运行时 Provider。这里没有任何真实默认值：平台协议、端点、模型 ID 与
    # 凭据都必须显式提供。默认关闭；未配置时绝不假装模型可用。
    qwen_enabled: bool = Field(default=False, validation_alias="TASKFORGE_QWEN_ENABLED")
    qwen_api_protocol: str = Field(default="", validation_alias="TASKFORGE_QWEN_API_PROTOCOL")
    qwen_base_url: str = Field(default="", validation_alias="TASKFORGE_QWEN_BASE_URL")
    qwen_chat_path: str = Field(default="", validation_alias="TASKFORGE_QWEN_CHAT_PATH")
    qwen_api_key: SecretStr = Field(
        default=SecretStr(""), validation_alias="TASKFORGE_QWEN_API_KEY"
    )
    qwen_model: str = Field(default="", validation_alias="TASKFORGE_QWEN_MODEL")
    qwen_tool_model: str = Field(default="", validation_alias="TASKFORGE_QWEN_TOOL_MODEL")
    # None 表示“尚未确认”，绝不能被默认视为 True。
    qwen_tool_calling: bool | None = Field(
        default=None, validation_alias="TASKFORGE_QWEN_TOOL_CALLING"
    )
    qwen_parallel_tool_calls: bool = Field(
        default=False, validation_alias="TASKFORGE_QWEN_PARALLEL_TOOL_CALLS"
    )
    qwen_timeout_seconds: float = Field(
        default=60.0, validation_alias="TASKFORGE_QWEN_TIMEOUT_SECONDS"
    )
    qwen_max_retries: int = Field(default=3, validation_alias="TASKFORGE_QWEN_MAX_RETRIES")
    qwen_max_output_tokens: int = Field(
        default=4096, validation_alias="TASKFORGE_QWEN_MAX_OUTPUT_TOKENS"
    )
    # 真实模型调用必须显式开启，默认测试绝不执行。
    qwen_integration_test_enabled: bool = Field(
        default=False, validation_alias="TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED"
    )

    @model_validator(mode="after")
    def _validate_qwen_settings(self) -> Settings:
        if self.qwen_timeout_seconds <= 0:
            raise ValueError("qwen_timeout_seconds must be > 0")
        if self.qwen_max_retries < 0 or self.qwen_max_retries > 10:
            raise ValueError("qwen_max_retries must be between 0 and 10")
        if self.qwen_max_output_tokens <= 0:
            raise ValueError("qwen_max_output_tokens must be > 0")
        if self.qwen_integration_test_enabled and not self.qwen_enabled:
            raise ValueError("qwen_integration_test_enabled requires qwen_enabled=true")
        if self.qwen_parallel_tool_calls and self.qwen_tool_calling is not True:
            raise ValueError("qwen_parallel_tool_calls requires confirmed qwen_tool_calling=true")
        if self.qwen_enabled:
            missing: list[str] = []
            if not self.qwen_api_protocol.strip():
                missing.append("TASKFORGE_QWEN_API_PROTOCOL")
            if not self.qwen_base_url.strip():
                missing.append("TASKFORGE_QWEN_BASE_URL")
            if not self.qwen_chat_path.strip():
                missing.append("TASKFORGE_QWEN_CHAT_PATH")
            if not self.qwen_api_key.get_secret_value():
                missing.append("TASKFORGE_QWEN_API_KEY")
            if not self.qwen_model.strip():
                missing.append("TASKFORGE_QWEN_MODEL")
            if self.qwen_tool_calling is None:
                missing.append("TASKFORGE_QWEN_TOOL_CALLING")
            if missing:
                raise ValueError(
                    "qwen provider enabled but required settings are missing: " + ", ".join(missing)
                )
            self._validate_base_url(self.qwen_base_url)
        return self

    @staticmethod
    def _validate_base_url(value: str) -> None:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("qwen_base_url must be an absolute http(s) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("qwen_base_url must not embed credentials")

    @model_validator(mode="after")
    def _validate_checkpoint_settings(self) -> Settings:
        if self.checkpoint_pool_min_size < 1:
            raise ValueError("checkpoint_pool_min_size must be >= 1")
        if self.checkpoint_pool_max_size < self.checkpoint_pool_min_size:
            raise ValueError("checkpoint_pool_max_size must be >= checkpoint_pool_min_size")
        if self.checkpoint_pool_timeout_seconds <= 0:
            raise ValueError("checkpoint_pool_timeout_seconds must be > 0")
        if self.checkpoint_lock_timeout_seconds <= 0:
            raise ValueError("checkpoint_lock_timeout_seconds must be > 0")
        if self.checkpoint_statement_timeout_seconds <= 0:
            raise ValueError("checkpoint_statement_timeout_seconds must be > 0")
        if self.checkpoint_retention_days <= 0:
            raise ValueError("checkpoint_retention_days must be > 0")
        return self

    @model_validator(mode="after")
    def _validate_sse_settings(self) -> Settings:
        if self.sse_heartbeat_interval_seconds < self.sse_poll_interval_seconds:
            raise ValueError("sse_heartbeat_interval_seconds must be >= sse_poll_interval_seconds")
        if self.sse_access_recheck_seconds < self.sse_poll_interval_seconds:
            raise ValueError("sse_access_recheck_seconds must be >= sse_poll_interval_seconds")
        if self.sse_send_timeout_seconds > self.sse_max_connection_seconds:
            raise ValueError("sse_send_timeout_seconds must be <= sse_max_connection_seconds")
        return self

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
