"""Application settings loaded from environment variables / .env."""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qsl, unquote, urlparse, urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url
from sqlalchemy.dialects.postgresql.asyncpg import PGDialect_asyncpg
from sqlalchemy.engine import URL
from sqlalchemy.exc import ArgumentError

_DEFAULT_SECRET = "change-me-please-use-a-long-random-secret"
_DEFAULT_DATABASE_USER = "taskforge"
_DEFAULT_DATABASE_PASSWORD = "taskforge"
_MIN_SECRET_BYTES = 32
_MIN_SECRET_DISTINCT_CHARS = 4
_ALLOWED_ENVIRONMENTS = frozenset({"development", "test", "production"})
_ENVIRONMENT_ALIASES = {
    "dev": "development",
    "development": "development",
    "test": "test",
    "prod": "production",
    "production": "production",
}
_ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
_PLACEHOLDER_SECRETS = frozenset(
    {
        "change-me",
        "changeme",
        "change_me",
        "default",
        "example",
        "password",
        "placeholder",
        "replace-me",
        "replace_me",
        "secret",
        "test-secret-key",
        "your-secret-key",
        "your_secret_key",
    }
)
_PLACEHOLDER_DATABASE_PASSWORDS = frozenset(
    {
        "change-me",
        "changeme",
        "change_me",
        "default",
        "example",
        "password",
        "postgres",
        "replace-me",
        "replace_me",
        "secret",
        "taskforge",
    }
)
_PLACEHOLDER_REDIS_PASSWORDS = frozenset(
    {
        "change-me",
        "changeme",
        "change_me",
        "default",
        "example",
        "password",
        "placeholder",
        "redis",
        "replace-me",
        "replace_me",
        "secret",
        "taskforge",
    }
)
# URL query parameters that can override the effective PostgreSQL identity or
# connection target. TLS/timeout parameters remain allowed. Names are compared
# after percent-decoding and case folding.
_DATABASE_QUERY_OVERRIDE_KEYS = frozenset(
    {
        "database",
        "dbname",
        "dsn",
        "host",
        "hostaddr",
        "passfile",
        "password",
        "port",
        "service",
        "user",
        "username",
    }
)


class SecurityConfigurationError(RuntimeError):
    """Raised when runtime security configuration is unsafe.

    Messages deliberately describe the rule, never the offending value, so a
    secret or database password cannot leak through logs or tracebacks.
    """


def _looks_like_placeholder(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in _PLACEHOLDER_SECRETS:
        return True
    return any(
        marker in normalized
        for marker in ("change-me", "changeme", "replace-with", "replace-me", "your-secret")
    )


class Settings(BaseSettings):
    """Runtime configuration. All values can be overridden by environment variables."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    def __init__(self, **values: Any) -> None:
        # Test-only escape hatch. Subprocesses inherit environment variables but
        # not Python class configuration, so tests need an explicit way to stop
        # Alembic/Checkpoint/Redis child processes from loading a developer .env.
        # Explicit ``_env_file=`` arguments still take precedence.
        if "_env_file" not in values and os.getenv(
            "TASKFORGE_DISABLE_DOTENV", ""
        ).strip().lower() in {"1", "true", "yes"}:
            values["_env_file"] = None
        if "redis_password" in values and "taskforge_redis_password" not in values:
            values["taskforge_redis_password"] = values.pop("redis_password")
        super().__init__(**values)

    # Application
    app_name: str = "TaskForge AI"
    debug: bool = False
    log_level: str = "INFO"
    # Default kept for construction compatibility, but validate_security()
    # requires an explicitly supplied ENVIRONMENT before the app may start.
    environment: str = "development"
    host: str = "0.0.0.0"
    port: int = 8000

    # PostgreSQL
    # Stored as SecretStr so repr/str/serialization cannot expose the password.
    # The ``database_url`` property below preserves the existing call sites
    # (Database, Alembic, checkpoint, verification scripts) without duplicating
    # secret access throughout the codebase.
    database_url_secret: SecretStr = Field(
        default=SecretStr("postgresql+asyncpg://taskforge:taskforge@localhost:5432/taskforge"),
        validation_alias=AliasChoices("DATABASE_URL", "database_url"),
        repr=False,
        exclude=True,
    )
    database_pool_size: int = Field(default=20, ge=1, le=100, validation_alias="DATABASE_POOL_SIZE")
    database_max_overflow: int = Field(
        default=10, ge=0, le=100, validation_alias="DATABASE_MAX_OVERFLOW"
    )
    database_pool_timeout_seconds: float = Field(
        default=3.0,
        gt=0,
        le=60,
        allow_inf_nan=False,
        validation_alias="DATABASE_POOL_TIMEOUT_SECONDS",
    )
    database_statement_timeout_seconds: float = Field(
        default=5.0,
        gt=0,
        le=300,
        allow_inf_nan=False,
        validation_alias="DATABASE_STATEMENT_TIMEOUT_SECONDS",
    )
    database_lock_timeout_seconds: float = Field(
        default=2.0,
        gt=0,
        le=60,
        allow_inf_nan=False,
        validation_alias="DATABASE_LOCK_TIMEOUT_SECONDS",
    )
    database_echo: bool = False

    # Redis
    # Stored as SecretStr so Settings repr/str/serialization cannot expose a
    # password embedded in REDIS_URL. The ``redis_url`` property preserves the
    # existing constructor, model_copy and client call sites; real connection
    # code always receives the unmasked value.
    redis_url_secret: SecretStr = Field(
        default=SecretStr("redis://localhost:6379/0"),
        validation_alias=AliasChoices("REDIS_URL", "redis_url"),
        repr=False,
        exclude=True,
    )
    # Namespaced on purpose: the shared host/VM environment already defines a
    # global REDIS_PASSWORD for other projects. Reading the generic name would
    # silently authenticate TaskForge against the wrong instance. Naming the
    # backing field ``taskforge_redis_password`` prevents ``populate_by_name``
    # from falling back to ``REDIS_PASSWORD`` in environment/dotenv sources;
    # Python callers keep using the ``redis_password`` property/kwarg.
    taskforge_redis_password: SecretStr = Field(
        default=SecretStr(""),
        validation_alias="TASKFORGE_REDIS_PASSWORD",
        repr=False,
        exclude=True,
    )

    # JWT
    # Empty by default: there is no usable public default. validate_security()
    # rejects empty, default, placeholder and weak values.
    jwt_secret_key: SecretStr = SecretStr("")
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    refresh_rotation_grace_seconds: int = 10

    # Auth policy
    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    rate_limit_enabled: bool = True
    # None means environment-derived default: disabled in production, enabled in dev/test.
    public_registration_enabled: bool | None = Field(
        default=None,
        validation_alias="TASKFORGE_PUBLIC_REGISTRATION_ENABLED",
    )

    # Batch 03-B-B pending queue admission. Pending is distinct from the
    # executing concurrency limit (running/waiting_approval).
    max_user_pending_tasks: int = Field(
        default=10, ge=1, le=100_000, validation_alias="MAX_USER_PENDING_TASKS"
    )
    max_global_pending_tasks: int = Field(
        default=100, ge=1, le=1_000_000, validation_alias="MAX_GLOBAL_PENDING_TASKS"
    )
    task_admission_lock_timeout_seconds: float = Field(
        default=2.0,
        gt=0,
        le=30,
        allow_inf_nan=False,
        validation_alias="TASK_ADMISSION_LOCK_TIMEOUT_SECONDS",
    )
    # Overall business budget for the admission critical section, from the
    # global lock wait through the Task/Run/Message writes. This is not an
    # unconditional hard deadline for an already-issued COMMIT.
    task_admission_transaction_timeout_seconds: float = Field(
        default=8.0,
        gt=0,
        le=60,
        allow_inf_nan=False,
        validation_alias="TASK_ADMISSION_TRANSACTION_TIMEOUT_SECONDS",
    )

    # Batch 03-B-A2 asynchronous Redis rate limiting. Limits are per minute;
    # windows are 60 seconds for both fixed and sliding policies.
    rate_limit_login_per_minute: int = Field(
        default=5, ge=1, le=1_000_000, validation_alias="RATE_LIMIT_LOGIN_PER_MINUTE"
    )
    rate_limit_register_per_minute: int = Field(
        default=5, ge=1, le=1_000_000, validation_alias="RATE_LIMIT_REGISTER_PER_MINUTE"
    )
    rate_limit_refresh_per_minute: int = Field(
        default=30, ge=1, le=1_000_000, validation_alias="RATE_LIMIT_REFRESH_PER_MINUTE"
    )
    rate_limit_ip_default_per_minute: int = Field(
        default=300, ge=1, le=1_000_000, validation_alias="RATE_LIMIT_IP_DEFAULT_PER_MINUTE"
    )
    rate_limit_user_default_per_minute: int = Field(
        default=60, ge=1, le=1_000_000, validation_alias="RATE_LIMIT_USER_DEFAULT_PER_MINUTE"
    )
    rate_limit_task_create_per_minute: int = Field(
        default=10, ge=1, le=1_000_000, validation_alias="RATE_LIMIT_TASK_CREATE_PER_MINUTE"
    )
    rate_limit_conversation_create_per_minute: int = Field(
        default=10, ge=1, le=1_000_000, validation_alias="RATE_LIMIT_CONVERSATION_CREATE_PER_MINUTE"
    )
    rate_limit_approval_decision_per_minute: int = Field(
        default=30,
        ge=1,
        le=1_000_000,
        validation_alias="RATE_LIMIT_APPROVAL_DECISION_PER_MINUTE",
    )
    rate_limit_run_query_per_minute: int = Field(
        default=120, ge=1, le=1_000_000, validation_alias="RATE_LIMIT_RUN_QUERY_PER_MINUTE"
    )
    rate_limit_sse_connect_per_minute: int = Field(
        default=10, ge=1, le=1_000_000, validation_alias="RATE_LIMIT_SSE_CONNECT_PER_MINUTE"
    )
    rate_limit_password_change_per_minute: int = Field(
        default=5,
        ge=1,
        le=1_000_000,
        validation_alias="RATE_LIMIT_PASSWORD_CHANGE_PER_MINUTE",
    )
    rate_limit_redis_io_timeout_seconds: float = Field(
        default=0.1,
        gt=0,
        le=5,
        allow_inf_nan=False,
        validation_alias="RATE_LIMIT_REDIS_IO_TIMEOUT_SECONDS",
    )
    rate_limit_redis_pool_size: int = Field(
        default=10, ge=1, le=100, validation_alias="RATE_LIMIT_REDIS_POOL_SIZE"
    )
    rate_limit_key_prefix: str = Field(default="tf:rl", validation_alias="RATE_LIMIT_KEY_PREFIX")
    rate_limit_circuit_failure_threshold: int = Field(
        default=5, ge=1, le=100, validation_alias="RATE_LIMIT_CIRCUIT_FAILURE_THRESHOLD"
    )
    rate_limit_circuit_open_seconds: float = Field(
        default=5.0,
        gt=0,
        le=300,
        allow_inf_nan=False,
        validation_alias="RATE_LIMIT_CIRCUIT_OPEN_SECONDS",
    )
    rate_limit_circuit_half_open_max_calls: int = Field(
        default=1, ge=1, le=10, validation_alias="RATE_LIMIT_CIRCUIT_HALF_OPEN_MAX_CALLS"
    )
    rate_limit_failure_log_interval_seconds: float = Field(
        default=10.0,
        gt=0,
        le=3600,
        allow_inf_nan=False,
        validation_alias="RATE_LIMIT_FAILURE_LOG_INTERVAL_SECONDS",
    )

    # CORS
    cors_origins: str = "http://localhost:5173,http://localhost:3000"

    # Reverse-proxy trust boundary (REV-P2-04). Disabled by default so forged
    # X-Forwarded-For / X-Forwarded-Proto headers are ignored unless explicitly
    # enabled with a narrow IP/CIDR allowlist (never '*').
    proxy_headers_enabled: bool = Field(
        default=False,
        validation_alias="TASKFORGE_PROXY_HEADERS_ENABLED",
    )
    forwarded_allow_ips: str = Field(
        default="",
        validation_alias="TASKFORGE_FORWARDED_ALLOW_IPS",
    )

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
    # Phase 03-C C-C durable account cancellation jobs.
    account_job_task_batch_size: int = Field(
        default=50,
        ge=1,
        le=500,
        validation_alias="TASKFORGE_ACCOUNT_JOB_TASK_BATCH_SIZE",
    )
    account_job_max_jobs_per_run: int = Field(
        default=5,
        ge=1,
        le=100,
        validation_alias="TASKFORGE_ACCOUNT_JOB_MAX_JOBS_PER_RUN",
    )
    account_job_lease_seconds: int = Field(
        default=120,
        ge=10,
        le=3600,
        validation_alias="TASKFORGE_ACCOUNT_JOB_LEASE_SECONDS",
    )
    account_job_retry_backoff_seconds: int = Field(
        default=15,
        ge=1,
        le=3600,
        validation_alias="TASKFORGE_ACCOUNT_JOB_RETRY_BACKOFF_SECONDS",
    )
    account_job_max_backoff_seconds: int = Field(
        default=300,
        ge=1,
        le=86_400,
        validation_alias="TASKFORGE_ACCOUNT_JOB_MAX_BACKOFF_SECONDS",
    )

    # Batch 03-A Runtime 控制面。默认关闭：没有 ExecutionHandler 时，
    # Coordinator 必须 fail-closed，绝不领取任务。
    runtime_enabled: bool = Field(default=False, validation_alias="TASKFORGE_RUNTIME_ENABLED")
    dispatcher_interval_seconds: float = Field(
        default=1.0, gt=0, validation_alias="TASKFORGE_DISPATCHER_INTERVAL_SECONDS"
    )
    shutdown_timeout_seconds: float = Field(
        default=30.0, gt=0, validation_alias="TASKFORGE_SHUTDOWN_TIMEOUT_SECONDS"
    )

    # Batch 03-B-A1 HTTP request body protection. Limits are enforced by the
    # pure ASGI BodyLimitMiddleware before FastAPI reads the body.
    body_limit_enabled: bool = Field(default=True, validation_alias="BODY_LIMIT_ENABLED")
    body_limit_auth_bytes: int = Field(
        default=16 * 1024, ge=1, validation_alias="BODY_LIMIT_AUTH_BYTES"
    )
    body_limit_default_bytes: int = Field(
        default=64 * 1024, ge=1, validation_alias="BODY_LIMIT_DEFAULT_BYTES"
    )
    body_limit_task_create_bytes: int = Field(
        default=1024 * 1024, ge=1, validation_alias="BODY_LIMIT_TASK_CREATE_BYTES"
    )
    body_limit_conversation_bytes: int = Field(
        default=8 * 1024, ge=1, validation_alias="BODY_LIMIT_CONVERSATION_BYTES"
    )
    body_limit_approval_bytes: int = Field(
        default=8 * 1024, ge=1, validation_alias="BODY_LIMIT_APPROVAL_BYTES"
    )
    body_read_idle_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        allow_inf_nan=False,
        validation_alias="BODY_READ_IDLE_TIMEOUT_SECONDS",
    )
    body_read_total_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        allow_inf_nan=False,
        validation_alias="BODY_READ_TOTAL_TIMEOUT_SECONDS",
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
    # Process-wide cap for the single-instance deployment. It is enforced
    # together with the per-user cap before the HTTP 200 response is created.
    sse_max_global_connections: int = Field(
        default=30,
        ge=1,
        le=10_000,
        validation_alias="TASKFORGE_SSE_MAX_GLOBAL_CONNECTIONS",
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
        default=1,
        ge=1,
        le=100,
        validation_alias="TASKFORGE_CHECKPOINT_POOL_MIN_SIZE",
    )
    checkpoint_pool_max_size: int = Field(
        default=6,
        ge=1,
        le=100,
        validation_alias="TASKFORGE_CHECKPOINT_POOL_MAX_SIZE",
    )
    checkpoint_pool_timeout_seconds: float = Field(
        default=3.0,
        gt=0,
        le=60,
        allow_inf_nan=False,
        validation_alias="TASKFORGE_CHECKPOINT_POOL_TIMEOUT_SECONDS",
    )
    checkpoint_lock_timeout_seconds: int = Field(
        default=5,
        gt=0,
        le=60,
        validation_alias="TASKFORGE_CHECKPOINT_LOCK_TIMEOUT_SECONDS",
    )
    checkpoint_statement_timeout_seconds: int = Field(
        default=30,
        gt=0,
        le=300,
        validation_alias="TASKFORGE_CHECKPOINT_STATEMENT_TIMEOUT_SECONDS",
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
    def _validate_pending_capacity_settings(self) -> Settings:
        if self.max_user_pending_tasks > self.max_global_pending_tasks:
            raise ValueError("max_user_pending_tasks must be <= max_global_pending_tasks")
        if (
            self.task_admission_transaction_timeout_seconds
            < self.task_admission_lock_timeout_seconds
        ):
            raise ValueError(
                "task_admission_transaction_timeout_seconds must be >= "
                "task_admission_lock_timeout_seconds"
            )
        return self

    @model_validator(mode="after")
    def _validate_account_job_settings(self) -> Settings:
        if self.account_job_max_backoff_seconds < self.account_job_retry_backoff_seconds:
            raise ValueError(
                "account_job_max_backoff_seconds must be >= " "account_job_retry_backoff_seconds"
            )
        if self.account_job_lease_seconds <= self.account_job_retry_backoff_seconds:
            raise ValueError(
                "account_job_lease_seconds must be > account_job_retry_backoff_seconds"
            )
        return self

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
    def _validate_body_limit_settings(self) -> Settings:
        if self.body_read_total_timeout_seconds < self.body_read_idle_timeout_seconds:
            raise ValueError(
                "body_read_total_timeout_seconds must be >= body_read_idle_timeout_seconds"
            )
        return self

    @field_validator("rate_limit_key_prefix")
    @classmethod
    def _validate_rate_limit_key_prefix(cls, value: str) -> str:
        if not value or len(value) > 64:
            raise ValueError("rate_limit_key_prefix must be 1-64 characters")
        if not all(character.isalnum() or character in ":_-" for character in value):
            raise ValueError("rate_limit_key_prefix contains unsupported characters")
        return value

    @model_validator(mode="after")
    def _validate_sse_settings(self) -> Settings:
        if self.sse_max_global_connections < self.sse_max_connections_per_user:
            raise ValueError("sse_max_global_connections must be >= sse_max_connections_per_user")
        if self.sse_heartbeat_interval_seconds < self.sse_poll_interval_seconds:
            raise ValueError("sse_heartbeat_interval_seconds must be >= sse_poll_interval_seconds")
        if self.sse_access_recheck_seconds < self.sse_poll_interval_seconds:
            raise ValueError("sse_access_recheck_seconds must be >= sse_poll_interval_seconds")
        if self.sse_send_timeout_seconds > self.sse_max_connection_seconds:
            raise ValueError("sse_send_timeout_seconds must be <= sse_max_connection_seconds")
        return self

    @field_validator("database_url_secret", mode="before")
    @classmethod
    def _coerce_database_url_secret(cls, value: object) -> object:
        # SQLAlchemy URL.__str__ hides passwords by default; preserve the real
        # connection string when callers pass a URL object explicitly.
        if isinstance(value, URL):
            return value.render_as_string(hide_password=False)
        return value

    @property
    def database_url(self) -> str:
        """Return the connection URL only for explicitly connection-bound code.

        Settings repr/str/model_dump intentionally exclude this value; callers
        that need a real URL (Database, Alembic, checkpoint, verification
        scripts) continue to use this compatibility accessor.
        """
        return self.database_url_secret.get_secret_value()

    @database_url.setter
    def database_url(self, value: str) -> None:
        # Preserve model_copy(update={"database_url": ...}) compatibility used by
        # verification scripts without exposing the value in serialization.
        self.database_url_secret = SecretStr(
            value.render_as_string(hide_password=False) if isinstance(value, URL) else str(value)
        )

    @property
    def redis_url(self) -> str:
        """Return the real Redis URL only to connection-bound code."""
        return self.redis_url_secret.get_secret_value()

    @redis_url.setter
    def redis_url(self, value: str) -> None:
        self.redis_url_secret = SecretStr(str(value))

    @property
    def redis_password(self) -> SecretStr:
        """Return the namespaced Redis password SecretStr."""
        return self.taskforge_redis_password

    @redis_password.setter
    def redis_password(self, value: SecretStr | str) -> None:
        self.taskforge_redis_password = (
            value if isinstance(value, SecretStr) else SecretStr(str(value))
        )

    def model_copy(
        self, *, update: Mapping[str, Any] | None = None, deep: bool = False
    ) -> Settings:
        """Keep legacy ``database_url``/``redis_url``/``redis_password`` updates working.

        The secret fields are excluded from Settings repr and serialization;
        scripts and tests continue to use the public names in model_copy updates.
        """
        if update is not None and (
            "database_url" in update or "redis_url" in update or "redis_password" in update
        ):
            normalized = dict(update)
            if "database_url" in normalized:
                value = normalized.pop("database_url")
                if isinstance(value, URL):
                    value = value.render_as_string(hide_password=False)
                normalized["database_url_secret"] = (
                    value if isinstance(value, SecretStr) else SecretStr(str(value))
                )
            if "redis_url" in normalized:
                redis_value = normalized.pop("redis_url")
                normalized["redis_url_secret"] = (
                    redis_value
                    if isinstance(redis_value, SecretStr)
                    else SecretStr(str(redis_value))
                )
            if "redis_password" in normalized:
                redis_pw = normalized.pop("redis_password")
                normalized["taskforge_redis_password"] = (
                    redis_pw if isinstance(redis_pw, SecretStr) else SecretStr(str(redis_pw))
                )
            update = normalized
        return super().model_copy(update=update, deep=deep)

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_public_registration_enabled(self) -> bool:
        """Production defaults to closed registration; dev/test remain open unless overridden."""
        if self.public_registration_enabled is not None:
            return self.public_registration_enabled
        return self.environment != "production"

    @property
    def environment_explicit(self) -> bool:
        """Whether ENVIRONMENT was supplied by the operator, not defaulted."""
        return "environment" in self.model_fields_set

    @field_validator("environment", mode="before")
    @classmethod
    def _normalise_environment(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise SecurityConfigurationError(
                "ENVIRONMENT must be explicitly set to development, test, or production"
            )
        normalized = _ENVIRONMENT_ALIASES.get(value.strip().lower())
        if normalized is None:
            raise SecurityConfigurationError(
                "ENVIRONMENT must be one of: development, test, production"
            )
        return normalized

    @field_validator("jwt_algorithm", mode="before")
    @classmethod
    def _normalise_jwt_algorithm(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise SecurityConfigurationError("JWT_ALGORITHM must be an HMAC algorithm")
        normalized = value.strip().upper()
        if normalized not in _ALLOWED_JWT_ALGORITHMS:
            raise SecurityConfigurationError("JWT_ALGORITHM must be one of: HS256, HS384, HS512")
        return normalized

    def validate_security(self) -> None:
        """Fail closed unless the runtime security configuration is safe.

        This is the single validation entry point used by application startup.
        It is intentionally explicit (not a constructor side effect) so settings
        can still be constructed for isolated unit tests that do not run the
        application, while every real startup path must call it before serving.
        """
        if not self.environment_explicit:
            raise SecurityConfigurationError(
                "ENVIRONMENT must be explicitly configured before the application starts"
            )
        if self.environment not in _ALLOWED_ENVIRONMENTS:
            raise SecurityConfigurationError(
                "ENVIRONMENT must be one of: development, test, production"
            )
        self._validate_jwt_secret()
        self._validate_cors_origins()
        self._validate_proxy_headers()
        if self.environment == "production":
            if self.debug:
                raise SecurityConfigurationError("DEBUG must be false in production")
            if not self.body_limit_enabled:
                raise SecurityConfigurationError("BODY_LIMIT_ENABLED must be true in production")
            if not self.rate_limit_enabled:
                raise SecurityConfigurationError("RATE_LIMIT_ENABLED must be true in production")
            self._validate_production_database_credentials()
            self._validate_production_redis_password()

    def validate_for_production(self) -> None:
        """Backward-compatible alias for validate_security()."""
        self.validate_security()

    def _validate_jwt_secret(self) -> None:
        if self.jwt_algorithm not in _ALLOWED_JWT_ALGORITHMS:
            raise SecurityConfigurationError("JWT_ALGORITHM must be one of: HS256, HS384, HS512")
        secret = self.jwt_secret_key.get_secret_value()
        if not secret or not secret.strip():
            raise SecurityConfigurationError("JWT_SECRET_KEY must be explicitly configured")
        if secret == _DEFAULT_SECRET or _looks_like_placeholder(secret):
            raise SecurityConfigurationError(
                "JWT_SECRET_KEY must not use a public default or placeholder value"
            )
        if len(secret.encode("utf-8")) < _MIN_SECRET_BYTES:
            raise SecurityConfigurationError(
                "JWT_SECRET_KEY must be at least 32 bytes when UTF-8 encoded"
            )
        if len(set(secret)) < _MIN_SECRET_DISTINCT_CHARS:
            raise SecurityConfigurationError("JWT_SECRET_KEY is too weak (insufficient diversity)")

    def _validate_cors_origins(self) -> None:
        for origin in self.cors_origins_list:
            self._validate_cors_origin(origin)

    def _validate_cors_origin(self, origin: str) -> None:
        if origin.lower() == "null" or "*" in origin:
            raise SecurityConfigurationError("CORS_ORIGINS must not use wildcard or null origins")
        if any(character.isspace() for character in origin):
            raise SecurityConfigurationError("CORS_ORIGINS entries must not contain whitespace")
        try:
            parsed = urlsplit(origin)
            _ = parsed.port  # validates the port and raises ValueError when malformed
        except ValueError:
            raise SecurityConfigurationError("CORS_ORIGINS contains a malformed origin") from None
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
            raise SecurityConfigurationError(
                "CORS_ORIGINS entries must be absolute http(s) origins"
            )
        if parsed.username is not None or parsed.password is not None:
            raise SecurityConfigurationError("CORS_ORIGINS entries must not embed credentials")
        if parsed.path or parsed.query or parsed.fragment:
            raise SecurityConfigurationError(
                "CORS_ORIGINS entries must not include a path, query, or fragment"
            )
        host = parsed.hostname.lower()
        if self.environment == "production":
            if parsed.scheme != "https":
                raise SecurityConfigurationError("Production CORS_ORIGINS entries must use https")
            if self._is_unsafe_cors_host(host):
                raise SecurityConfigurationError(
                    "Production CORS_ORIGINS must not use localhost, loopback, "
                    "or unspecified origins"
                )

    @staticmethod
    def _is_unsafe_cors_host(host: str) -> bool:
        # DNS names may legally end with a dot (absolute FQDN). Normalise it
        # for the special-host check instead of rejecting all trailing dots.
        normalized = host.strip().lower().rstrip(".")
        if normalized == "localhost" or normalized.endswith(".localhost"):
            return True
        try:
            address = ipaddress.ip_address(normalized)
        except ValueError:
            return False
        if address.is_loopback or address.is_unspecified:
            return True
        if isinstance(address, ipaddress.IPv6Address):
            mapped = address.ipv4_mapped
            if mapped is not None and (mapped.is_loopback or mapped.is_unspecified):
                return True
        return False

    def _validate_production_database_credentials(self) -> None:
        raw_url = self.database_url
        # SQLAlchemy treats a '?' after a literal '#' as a query while urlsplit
        # treats it as a fragment. Database URLs have no valid fragment, so
        # reject the ambiguity instead of attempting to rewrite the value.
        if "#" in raw_url:
            raise SecurityConfigurationError(
                "DATABASE_URL must not contain a fragment in production"
            )

        try:
            url = make_url(raw_url)
        except (ArgumentError, TypeError, ValueError):
            raise SecurityConfigurationError("DATABASE_URL is not a valid PostgreSQL URL") from None
        if url.drivername not in {"postgresql+asyncpg", "postgresql", "postgres"} or not url.host:
            raise SecurityConfigurationError(
                "DATABASE_URL must be an absolute PostgreSQL URL in production"
            )

        sensitive_query_keys: set[str] = set()
        seen_query_keys: set[str] = set()

        def _normalise_query_key(raw_key: object) -> str:
            key = unquote(str(raw_key)).strip().lower()
            if (
                not key
                or "%" in key
                or any(ord(character) < 0x20 or ord(character) == 0x7F for character in key)
            ):
                raise SecurityConfigurationError("DATABASE_URL contains an invalid query parameter")
            return key

        # SQLAlchemy is authoritative for the final Query mapping. Values can
        # be a list when a key is repeated.
        for raw_key, value in url.query.items():
            key = _normalise_query_key(raw_key)
            if key in seen_query_keys:
                raise SecurityConfigurationError(
                    "DATABASE_URL must not repeat credential or connection-target query parameters"
                )
            seen_query_keys.add(key)
            if isinstance(value, tuple | list):
                raise SecurityConfigurationError(
                    "DATABASE_URL must not repeat credential or connection-target query parameters"
                )
            if not isinstance(value, str):
                raise SecurityConfigurationError("DATABASE_URL contains an invalid query parameter")
            if key in _DATABASE_QUERY_OVERRIDE_KEYS:
                sensitive_query_keys.add(key)
                if not value.strip():
                    raise SecurityConfigurationError(
                        "DATABASE_URL must not use empty credential or "
                        "connection-target query parameters"
                    )

        # SQLAlchemy drops blank query values while parsing. Re-scan the raw
        # query (now known to contain no literal '#') so an empty credential or
        # target override cannot hide behind that normalization.
        try:
            raw_query = urlsplit(raw_url).query
        except ValueError:
            raise SecurityConfigurationError("DATABASE_URL is not a valid PostgreSQL URL") from None
        raw_seen_keys: set[str] = set()
        for raw_key, raw_value in parse_qsl(raw_query, keep_blank_values=True):
            key = _normalise_query_key(raw_key)
            if key in raw_seen_keys:
                raise SecurityConfigurationError(
                    "DATABASE_URL must not repeat credential or connection-target query parameters"
                )
            raw_seen_keys.add(key)
            if key in _DATABASE_QUERY_OVERRIDE_KEYS:
                sensitive_query_keys.add(key)
                if not raw_value.strip():
                    raise SecurityConfigurationError(
                        "DATABASE_URL must not use empty credential or "
                        "connection-target query parameters"
                    )

        # Validation must cover the credentials SQLAlchemy/asyncpg will actually
        # use, not only the URL userinfo.
        try:
            _args, connect_args = PGDialect_asyncpg().create_connect_args(url)  # type: ignore[no-untyped-call]
        except (ArgumentError, TypeError, ValueError):
            raise SecurityConfigurationError("DATABASE_URL is not a valid PostgreSQL URL") from None
        effective_user = connect_args.get("user")
        effective_password = connect_args.get("password")
        if not isinstance(effective_user, str) or isinstance(effective_password, tuple | list):
            raise SecurityConfigurationError(
                "DATABASE_URL must resolve to exactly one database username and password"
            )
        if effective_password is None:
            # an explicitly empty URL password is omitted by the dialect
            effective_password = ""
        if not isinstance(effective_password, str):
            raise SecurityConfigurationError(
                "DATABASE_URL must resolve to exactly one database username and password"
            )
        self._validate_production_database_identity(effective_user, effective_password)

        if sensitive_query_keys:
            raise SecurityConfigurationError(
                "DATABASE_URL must not override credentials or connection target "
                "via query parameters"
            )

    @staticmethod
    def _validate_production_database_identity(username: str, password: str) -> None:
        if not username.strip():
            raise SecurityConfigurationError(
                "DATABASE_URL must include a database username in production"
            )
        if username.strip().lower() == _DEFAULT_DATABASE_USER:
            raise SecurityConfigurationError(
                "DATABASE_URL must not use the public default username in production"
            )
        if not password:
            raise SecurityConfigurationError(
                "DATABASE_URL must use a non-empty password in production"
            )
        normalized_password = password.strip().lower()
        if (
            normalized_password == _DEFAULT_DATABASE_PASSWORD
            or normalized_password in _PLACEHOLDER_DATABASE_PASSWORDS
            or _looks_like_placeholder(password)
        ):
            raise SecurityConfigurationError(
                "DATABASE_URL must not use a default or placeholder password in production"
            )

    def _validate_production_redis_password(self) -> None:
        password = self.redis_password.get_secret_value()
        if not password or not password.strip():
            raise SecurityConfigurationError(
                "TASKFORGE_REDIS_PASSWORD must be explicitly configured in production"
            )
        normalized = password.strip().lower()
        if normalized in _PLACEHOLDER_REDIS_PASSWORDS or _looks_like_placeholder(password):
            raise SecurityConfigurationError(
                "TASKFORGE_REDIS_PASSWORD must not use a default or placeholder "
                "password in production"
            )

    def resolve_trusted_proxy_networks(
        self,
    ) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        """Validate and parse ``TASKFORGE_FORWARDED_ALLOW_IPS`` once.

        Always raises ``SecurityConfigurationError`` on invalid, wildcard,
        overly broad, or missing-when-enabled allowlists so ``create_app()``
        and ``validate_security()`` share a single fail-closed contract.
        """
        from app.core.proxy_headers import parse_trusted_proxy_networks

        raw = self.forwarded_allow_ips.strip()
        if not self.proxy_headers_enabled:
            if raw:
                try:
                    parse_trusted_proxy_networks(raw)
                except ValueError as exc:
                    raise SecurityConfigurationError(str(exc)) from None
            return ()
        if not raw:
            raise SecurityConfigurationError(
                "TASKFORGE_FORWARDED_ALLOW_IPS must be explicitly configured when "
                "TASKFORGE_PROXY_HEADERS_ENABLED is true"
            )
        try:
            return parse_trusted_proxy_networks(raw)
        except ValueError as exc:
            raise SecurityConfigurationError(str(exc)) from None

    def _validate_proxy_headers(self) -> None:
        self.resolve_trusted_proxy_networks()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
