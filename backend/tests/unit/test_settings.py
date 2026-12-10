"""Unit tests for Settings and runtime security configuration."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import make_url
from sqlalchemy.dialects.postgresql.asyncpg import PGDialect_asyncpg

from app.core.config import (
    _DEFAULT_SECRET,
    SecurityConfigurationError,
    Settings,
    get_settings,
)

STRONG_SECRET = "unit-test-secret-0123456789abcdef0123456789abcdef"
STRONG_DATABASE_URL = "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge"
STRONG_REDIS_PASSWORD = "redis-strong-password-0123456789abcdef"
PRODUCTION_CORS = "https://app.example.com"


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "environment": "test",
        "jwt_secret_key": STRONG_SECRET,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _production(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "environment": "production",
        "jwt_secret_key": STRONG_SECRET,
        "database_url": STRONG_DATABASE_URL,
        "redis_password": STRONG_REDIS_PASSWORD,
        "cors_origins": PRODUCTION_CORS,
    }
    base.update(overrides)
    return _settings(**base)


def test_defaults_and_cors_parsing() -> None:
    settings = _settings(cors_origins="http://a, http://b")
    assert settings.cors_origins_list == ["http://a", "http://b"]
    assert settings.access_token_expire_minutes == 15
    assert settings.refresh_token_expire_days == 7


def test_production_rejects_default_secret() -> None:
    settings = _production(jwt_secret_key=_DEFAULT_SECRET)
    with pytest.raises(SecurityConfigurationError):
        settings.validate_for_production()


def test_production_rejects_short_secret() -> None:
    settings = _production(jwt_secret_key="short")
    with pytest.raises(SecurityConfigurationError):
        settings.validate_for_production()


def test_production_rejects_default_credentials() -> None:
    settings = _production(
        database_url="postgresql+asyncpg://taskforge:taskforge@db:5432/taskforge"
    )
    with pytest.raises(SecurityConfigurationError):
        settings.validate_for_production()


def test_production_accepts_safe_config() -> None:
    settings = _production()
    settings.validate_for_production()


def test_production_rejects_disabled_body_limit() -> None:
    settings = _production(body_limit_enabled=False)
    with pytest.raises(SecurityConfigurationError, match="BODY_LIMIT_ENABLED"):
        settings.validate_for_production()


def test_prod_alias_rejects_disabled_body_limit() -> None:
    settings = _production(environment="prod", body_limit_enabled=False)
    with pytest.raises(SecurityConfigurationError, match="BODY_LIMIT_ENABLED"):
        settings.validate_for_production()


def test_development_and_test_may_explicitly_disable_body_limit() -> None:
    for environment in ("development", "test"):
        settings = _settings(environment=environment, body_limit_enabled=False)
        settings.validate_security()


def test_default_body_limit_is_enabled() -> None:
    assert _settings().body_limit_enabled is True


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), float("-inf"), "abc"])
def test_body_read_timeouts_must_be_finite_positive(value: object) -> None:
    for field in (
        "body_read_idle_timeout_seconds",
        "body_read_total_timeout_seconds",
    ):
        with pytest.raises(ValidationError):
            _settings(**{field: value})


def test_body_timeout_validation_does_not_echo_other_settings() -> None:
    secret = STRONG_SECRET
    with pytest.raises(ValidationError) as excinfo:
        _settings(body_read_idle_timeout_seconds=float("inf"))
    assert secret not in str(excinfo.value)


def test_production_rejects_disabled_rate_limit() -> None:
    with pytest.raises(SecurityConfigurationError, match="RATE_LIMIT_ENABLED"):
        _production(rate_limit_enabled=False).validate_for_production()


def test_prod_alias_rejects_disabled_rate_limit() -> None:
    with pytest.raises(SecurityConfigurationError, match="RATE_LIMIT_ENABLED"):
        _production(environment="prod", rate_limit_enabled=False).validate_for_production()


def test_development_and_test_may_disable_rate_limit() -> None:
    for environment in ("development", "test"):
        _settings(environment=environment, rate_limit_enabled=False).validate_security()


def test_rate_limit_defaults_are_frozen() -> None:
    settings = _settings()
    assert settings.rate_limit_enabled is True
    assert settings.rate_limit_login_per_minute == 5
    assert settings.rate_limit_register_per_minute == 5
    assert settings.rate_limit_refresh_per_minute == 30
    assert settings.rate_limit_ip_default_per_minute == 300
    assert settings.rate_limit_user_default_per_minute == 60
    assert settings.rate_limit_task_create_per_minute == 10
    assert settings.rate_limit_conversation_create_per_minute == 10
    assert settings.rate_limit_approval_decision_per_minute == 30
    assert settings.rate_limit_run_query_per_minute == 120
    assert settings.rate_limit_sse_connect_per_minute == 10
    assert settings.rate_limit_password_change_per_minute == 5


def test_pending_capacity_defaults_are_frozen() -> None:
    settings = _settings()
    assert settings.max_user_pending_tasks == 10
    assert settings.max_global_pending_tasks == 100
    assert settings.task_admission_lock_timeout_seconds == 2.0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_user_pending_tasks", 0),
        ("max_user_pending_tasks", -1),
        ("max_global_pending_tasks", 0),
        ("task_admission_lock_timeout_seconds", 0),
        ("task_admission_lock_timeout_seconds", float("inf")),
        ("task_admission_lock_timeout_seconds", float("nan")),
    ],
)
def test_pending_capacity_config_validation(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


def test_user_pending_cannot_exceed_global_pending() -> None:
    with pytest.raises(ValidationError, match="max_user_pending_tasks"):
        _settings(max_user_pending_tasks=11, max_global_pending_tasks=10)


def test_batch_d_resource_defaults_are_frozen() -> None:
    settings = _settings()
    assert settings.database_pool_size == 20
    assert settings.database_max_overflow == 10
    assert settings.database_pool_timeout_seconds == 3.0
    assert settings.database_statement_timeout_seconds == 5.0
    assert settings.database_lock_timeout_seconds == 2.0
    assert settings.task_admission_transaction_timeout_seconds == 8.0
    assert settings.checkpoint_pool_min_size == 1
    assert settings.checkpoint_pool_max_size == 6
    assert settings.checkpoint_pool_timeout_seconds == 3.0
    assert settings.sse_max_connections_per_user == 5
    assert settings.sse_max_global_connections == 30


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("database_pool_size", 0),
        ("database_pool_size", 101),
        ("database_max_overflow", -1),
        ("database_max_overflow", 101),
        ("database_pool_timeout_seconds", 0),
        ("database_pool_timeout_seconds", float("inf")),
        ("database_statement_timeout_seconds", 0),
        ("database_lock_timeout_seconds", 0),
        ("task_admission_transaction_timeout_seconds", 0),
        ("checkpoint_pool_timeout_seconds", 0),
        ("checkpoint_lock_timeout_seconds", 0),
        ("checkpoint_lock_timeout_seconds", -1),
        ("checkpoint_lock_timeout_seconds", 61),
        ("checkpoint_lock_timeout_seconds", 10**12),
        ("checkpoint_lock_timeout_seconds", float("inf")),
        ("checkpoint_statement_timeout_seconds", 0),
        ("checkpoint_statement_timeout_seconds", -1),
        ("checkpoint_statement_timeout_seconds", 301),
        ("checkpoint_statement_timeout_seconds", 10**12),
        ("checkpoint_statement_timeout_seconds", float("nan")),
        ("sse_max_global_connections", 0),
    ],
)
def test_batch_d_resource_config_validation(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


def test_checkpoint_timeout_maxima_are_accepted() -> None:
    settings = _settings(
        checkpoint_lock_timeout_seconds=60,
        checkpoint_statement_timeout_seconds=300,
    )
    assert settings.checkpoint_lock_timeout_seconds == 60
    assert settings.checkpoint_statement_timeout_seconds == 300


def test_admission_transaction_budget_must_cover_lock_wait() -> None:
    with pytest.raises(ValidationError, match="task_admission_transaction_timeout_seconds"):
        _settings(
            task_admission_lock_timeout_seconds=5,
            task_admission_transaction_timeout_seconds=4,
        )


def test_global_sse_capacity_must_cover_per_user_capacity() -> None:
    with pytest.raises(ValidationError, match="sse_max_global_connections"):
        _settings(sse_max_connections_per_user=5, sse_max_global_connections=4)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rate_limit_redis_io_timeout_seconds", 0),
        ("rate_limit_redis_io_timeout_seconds", float("inf")),
        ("rate_limit_redis_pool_size", 0),
        ("rate_limit_redis_pool_size", 101),
        ("rate_limit_key_prefix", ""),
        ("rate_limit_key_prefix", "bad prefix"),
        ("rate_limit_key_prefix", "x" * 65),
        ("rate_limit_circuit_failure_threshold", 0),
        ("rate_limit_circuit_open_seconds", float("nan")),
        ("rate_limit_circuit_half_open_max_calls", 0),
    ],
)
def test_rate_limit_config_validation(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


def test_redis_url_secret_hides_password_from_repr_and_dumps() -> None:
    fake = "redis://:fake-redis-password-abc@127.0.0.1:6399/0"
    settings = _settings(redis_url=fake)
    assert settings.redis_url == fake
    assert "fake-redis-password-abc" not in repr(settings)
    assert "fake-redis-password-abc" not in str(settings)
    assert "fake-redis-password-abc" not in settings.model_dump_json()
    dumped = settings.model_dump()
    assert "redis_url" not in dumped
    assert "redis_url_secret" not in dumped
    assert all("fake-redis-password-abc" not in str(value) for value in dumped.values())


def test_redis_url_secret_env_alias_and_model_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    from_env = "redis://:fake-env-password@127.0.0.1:6398/0"
    monkeypatch.setenv("REDIS_URL", from_env)
    settings = Settings(_env_file=None, environment="test", jwt_secret_key=STRONG_SECRET)
    assert settings.redis_url == from_env
    assert "fake-env-password" not in repr(settings)

    copied = settings.model_copy(
        update={"redis_url": "redis://:fake-copy-password@127.0.0.1:6397/1"}
    )
    assert copied.redis_url == "redis://:fake-copy-password@127.0.0.1:6397/1"
    assert "fake-copy-password" not in repr(copied)
    assert "fake-copy-password" not in copied.model_dump_json()


def test_redis_client_receives_unmasked_url() -> None:
    from app.core.redis import RedisClient

    settings = _settings(redis_url="redis://:fake-conn-password@127.0.0.1:6399/0")
    client = RedisClient(settings)
    kwargs = client._client.connection_pool.connection_kwargs  # noqa: SLF001
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 6399
    assert kwargs["password"] == "fake-conn-password"


# --------------------------------------------------------------------- JWT


def test_missing_secret_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    settings = Settings(_env_file=None, environment="test")
    with pytest.raises(SecurityConfigurationError, match="JWT_SECRET_KEY"):
        settings.validate_security()


def test_empty_secret_is_rejected() -> None:
    settings = _settings(jwt_secret_key="")
    with pytest.raises(SecurityConfigurationError, match="JWT_SECRET_KEY"):
        settings.validate_security()


def test_repository_default_secret_is_rejected_in_every_environment() -> None:
    for environment in ("development", "test", "production"):
        settings = _settings(environment=environment, jwt_secret_key=_DEFAULT_SECRET)
        with pytest.raises(SecurityConfigurationError, match="public default"):
            settings.validate_security()


def test_placeholder_secret_is_rejected() -> None:
    for placeholder in ("change-me", "changeme", "replace-with-strong-secret", "your-secret-key"):
        settings = _settings(jwt_secret_key=placeholder)
        with pytest.raises(SecurityConfigurationError, match="placeholder"):
            settings.validate_security()


def test_secret_shorter_than_32_bytes_is_rejected() -> None:
    settings = _settings(jwt_secret_key="0123456789abcdef0123456789abcde")  # 31 ASCII bytes
    with pytest.raises(SecurityConfigurationError, match="32 bytes"):
        settings.validate_security()


def test_low_diversity_secret_is_rejected() -> None:
    settings = _settings(jwt_secret_key="x" * 64)
    with pytest.raises(SecurityConfigurationError, match="too weak"):
        settings.validate_security()


def test_32_byte_ascii_secret_is_accepted() -> None:
    settings = _settings(jwt_secret_key="0123456789abcdef0123456789abcdef")
    settings.validate_security()


def test_multi_byte_utf8_secret_is_measured_in_bytes() -> None:
    # 24 characters, 72 UTF-8 bytes, enough distinct characters.
    settings = _settings(jwt_secret_key="密钥安全测试密钥安全测试密钥安全测试密钥安全测试")
    settings.validate_security()


def test_secret_str_does_not_expose_the_value() -> None:
    settings = _settings()
    assert STRONG_SECRET not in repr(settings.jwt_secret_key)
    assert STRONG_SECRET not in str(settings.jwt_secret_key)
    assert settings.jwt_secret_key.get_secret_value() == STRONG_SECRET


def test_non_hmac_jwt_algorithm_is_rejected() -> None:
    with pytest.raises(SecurityConfigurationError, match="JWT_ALGORITHM"):
        _settings(jwt_algorithm="none")


# --------------------------------------------------------------- ENVIRONMENT


def test_missing_environment_is_rejected_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    settings = Settings(_env_file=None, jwt_secret_key=STRONG_SECRET)
    assert settings.environment == "development"
    assert settings.environment_explicit is False
    with pytest.raises(SecurityConfigurationError, match="ENVIRONMENT"):
        settings.validate_security()


def test_prod_alias_is_normalised_to_production() -> None:
    settings = _settings(environment="prod")
    assert settings.environment == "production"
    assert settings.environment_explicit is True


def test_development_alias_is_normalised() -> None:
    settings = _settings(environment=" DEV ")
    assert settings.environment == "development"


def test_unknown_environment_is_rejected() -> None:
    with pytest.raises(SecurityConfigurationError, match="ENVIRONMENT"):
        _settings(environment="staging")


def test_development_and_test_environments_are_accepted() -> None:
    for environment in ("development", "test"):
        settings = _settings(environment=environment)
        settings.validate_security()


# ------------------------------------------------------- DATABASE CREDENTIALS


def test_production_rejects_default_database_username() -> None:
    settings = _production(
        database_url="postgresql+asyncpg://taskforge:strong-password-123@db:5432/taskforge"
    )
    with pytest.raises(SecurityConfigurationError, match="default username"):
        settings.validate_security()


def test_production_rejects_default_database_password() -> None:
    settings = _production(database_url="postgresql+asyncpg://app:taskforge@db:5432/taskforge")
    with pytest.raises(SecurityConfigurationError, match="default or placeholder password"):
        settings.validate_security()


def test_production_rejects_empty_database_password() -> None:
    settings = _production(database_url="postgresql+asyncpg://app:@db:5432/taskforge")
    with pytest.raises(SecurityConfigurationError, match="non-empty password"):
        settings.validate_security()


def test_production_rejects_placeholder_database_password() -> None:
    for password in ("change-me", "password", "replace-with-strong-random-password"):
        settings = _production(
            database_url=f"postgresql+asyncpg://app:{password}@db:5432/taskforge"
        )
        with pytest.raises(SecurityConfigurationError, match="default or placeholder password"):
            settings.validate_security()


def test_production_rejects_malformed_database_url_without_echoing_it() -> None:
    settings = _production(database_url="postgresql+asyncpg://app:secret@/taskforge")
    with pytest.raises(SecurityConfigurationError) as excinfo:
        settings.validate_security()
    assert "secret" not in str(excinfo.value)


def test_production_password_is_never_echoed_in_errors() -> None:
    password = "another-valuable-password"
    settings = _production(
        database_url=f"postgresql+asyncpg://taskforge:{password}@db:5432/taskforge"
    )
    with pytest.raises(SecurityConfigurationError) as excinfo:
        settings.validate_security()
    assert password not in str(excinfo.value)
    assert "taskforge:taskforge" not in str(excinfo.value)


def test_test_environment_may_use_isolated_default_credentials() -> None:
    settings = _settings(database_url="postgresql+asyncpg://taskforge:taskforge@localhost/db")
    settings.validate_security()


def test_development_is_not_subject_to_production_database_restrictions() -> None:
    settings = _settings(
        environment="development",
        database_url=(
            "postgresql+asyncpg://taskforge:taskforge@localhost/db?user=taskforge&password=taskforge"
        ),
    )
    settings.validate_security()


# ------------------------------------------- DATABASE EFFECTIVE CONNECT ARGS


def test_production_rejects_query_user_override_even_with_strong_userinfo() -> None:
    settings = _production(
        database_url=(
            "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge" "?user=taskforge"
        )
    )
    # The effective asyncpg username is the query value, not "app".
    with pytest.raises(SecurityConfigurationError, match="default username"):
        settings.validate_security()


def test_production_rejects_query_password_override_even_with_strong_userinfo() -> None:
    settings = _production(
        database_url=(
            "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge" "?password=taskforge"
        )
    )
    with pytest.raises(SecurityConfigurationError, match="default or placeholder password"):
        settings.validate_security()


def test_production_rejects_percent_encoded_query_password_value() -> None:
    settings = _production(
        database_url=(
            "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge" "?password=t%61skforge"
        )
    )
    with pytest.raises(SecurityConfigurationError, match="default or placeholder password"):
        settings.validate_security()


def test_production_rejects_blank_query_credential_values() -> None:
    for query in ("user=", "password=", "username="):
        settings = _production(
            database_url=("postgresql+asyncpg://app:strong-password-123@db:5432/taskforge?" + query)
        )
        with pytest.raises(SecurityConfigurationError, match="query parameters"):
            settings.validate_security()


def test_production_rejects_percent_encoded_query_key_names() -> None:
    for query in (
        "user%6Eame=other-app",
        "%75ser=other-app",
        "%70assword=another-strong-password",
    ):
        settings = _production(
            database_url=("postgresql+asyncpg://app:strong-password-123@db:5432/taskforge?" + query)
        )
        with pytest.raises(SecurityConfigurationError, match="query parameters"):
            settings.validate_security()


def test_production_rejects_query_key_case_variants() -> None:
    for query in ("USER=taskforge", "PASSWORD=taskforge", "UserName=taskforge"):
        settings = _production(
            database_url=("postgresql+asyncpg://app:strong-password-123@db:5432/taskforge?" + query)
        )
        with pytest.raises(SecurityConfigurationError, match="query parameters"):
            settings.validate_security()


def test_production_rejects_duplicate_query_credential_keys() -> None:
    for query in ("user=a&user=b", "PASSWORD=a&password=b"):
        settings = _production(
            database_url=("postgresql+asyncpg://app:strong-password-123@db:5432/taskforge?" + query)
        )
        with pytest.raises(SecurityConfigurationError, match="repeat"):
            settings.validate_security()


def test_production_rejects_query_target_overrides() -> None:
    for query in ("host=evil", "port=6543", "database=other", "dbname=other"):
        settings = _production(
            database_url=("postgresql+asyncpg://app:strong-password-123@db:5432/taskforge?" + query)
        )
        with pytest.raises(SecurityConfigurationError, match="query parameters"):
            settings.validate_security()


@pytest.mark.parametrize(
    ("fragment", "effective_key", "effective_value"),
    [
        ("host=evil&database=taskforge", "host", "evil"),
        ("port=6543", "port", 6543),
        ("database=other", "database", "other"),
        ("user=taskforge", "user", "taskforge"),
        ("password=taskforge", "password", "taskforge"),
    ],
)
def test_fragment_override_is_parsed_by_dialect_but_rejected(
    fragment: str, effective_key: str, effective_value: object
) -> None:
    raw = "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge" f"#?{fragment}"
    # Prove the bypass vector is real at the SQLAlchemy/asyncpg layer.
    _, connect_args = PGDialect_asyncpg().create_connect_args(make_url(raw))
    assert connect_args[effective_key] == effective_value

    settings = _production(database_url=raw)
    with pytest.raises(SecurityConfigurationError, match="fragment"):
        settings.validate_security()


def test_fragment_with_normal_query_is_rejected() -> None:
    settings = _production(
        database_url=(
            "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge"
            "?ssl=require#?host=evil"
        )
    )
    with pytest.raises(SecurityConfigurationError, match="fragment"):
        settings.validate_security()


def test_production_rejects_strong_query_credential_values_by_policy() -> None:
    settings = _production(
        database_url=(
            "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge"
            "?user=other-app&password=another-strong-password"
        )
    )
    with pytest.raises(SecurityConfigurationError, match="query parameters"):
        settings.validate_security()


def test_production_allows_non_credential_postgres_query_options() -> None:
    settings = _production(
        database_url=(
            "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge"
            "?ssl=require&connect_timeout=10"
        )
    )
    settings.validate_security()


# --------------------------------------------------- DATABASE PASSWORD MASKING

TEST_DATABASE_URL = "postgresql+asyncpg://test_user:unique_test_password_123@localhost:5432/test_db"


def test_database_url_is_masked_in_repr_str_and_serialization() -> None:
    settings = _settings(database_url=TEST_DATABASE_URL)

    assert "unique_test_password_123" not in repr(settings)
    assert "unique_test_password_123" not in str(settings)
    assert "unique_test_password_123" not in repr(settings.model_dump())
    assert "unique_test_password_123" not in settings.model_dump_json()
    assert "database_url_secret" not in settings.model_dump()
    assert "database_url_secret" not in settings.model_dump_json()


def test_database_url_property_and_model_copy_remain_usable() -> None:
    settings = _settings(database_url=TEST_DATABASE_URL)
    assert settings.database_url == TEST_DATABASE_URL

    replacement = "postgresql+asyncpg://other_user:another_password_456@localhost:5432/other"
    copied = settings.model_copy(update={"database_url": replacement})
    assert copied.database_url == replacement
    assert "another_password_456" not in repr(copied)
    assert "another_password_456" not in copied.model_dump_json()


def test_database_url_model_copy_accepts_sqlalchemy_url() -> None:
    url = make_url(TEST_DATABASE_URL)
    settings = _settings(database_url=url)
    assert settings.database_url == TEST_DATABASE_URL

    copied = settings.model_copy(update={"database_url": url.set(database="other_db")})
    assert copied.database_url.endswith("/other_db")
    assert "unique_test_password_123" in copied.database_url
    assert "unique_test_password_123" not in repr(copied)


def test_database_url_environment_alias_still_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    settings = Settings(
        _env_file=None,
        environment="test",
        jwt_secret_key=STRONG_SECRET,
    )
    assert settings.database_url == TEST_DATABASE_URL


# ------------------------------------------------------------------- CORS


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "https://*.example.com",
        "http://app.example.com",
        "https://localhost:443",
        "https://127.0.0.1",
        "https://[::1]",
        "https://localhost.",
        "https://127.0.0.1.",
        "https://0.0.0.0",
        "https://[::]",
        "https://[::ffff:127.0.0.1]",
        "https://[::ffff:0.0.0.0]",
        "https://LOCALHOST.",
        "https://sub.localhost.",
        "https://user:password@app.example.com",
        "https://app.example.com/path",
        "https://app.example.com/",
        "https://app.example.com?query=1",
        "https://app.example.com#fragment",
        "not-an-origin",
        "https://",
        "null",
    ],
)
def test_production_rejects_unsafe_cors_origins(origin: str) -> None:
    settings = _production(cors_origins=origin)
    with pytest.raises(SecurityConfigurationError):
        settings.validate_security()


def test_production_accepts_explicit_https_origin() -> None:
    settings = _production(cors_origins="https://app.example.com")
    settings.validate_security()


def test_production_accepts_public_fqdn_and_public_ipv6_origins() -> None:
    for origin in (
        "https://app.example.com.",
        "https://api.example.com",
        "https://[2001:db8::1]",
    ):
        settings = _production(cors_origins=origin)
        settings.validate_security()


def test_production_allows_empty_cors_for_same_origin_deployment() -> None:
    settings = _production(cors_origins="")
    settings.validate_security()


def test_production_rejects_one_invalid_origin_among_valid_ones() -> None:
    settings = _production(cors_origins="https://app.example.com,http://insecure.example.com")
    with pytest.raises(SecurityConfigurationError):
        settings.validate_security()


def test_development_allows_http_and_localhost_origins() -> None:
    settings = _settings(
        environment="development",
        cors_origins="http://localhost:5173,http://localhost:3000",
    )
    settings.validate_security()


def test_test_environment_allows_isolated_http_origin() -> None:
    settings = _settings(environment="test", cors_origins="http://testserver")
    settings.validate_security()


def test_wildcard_cors_is_rejected_in_every_environment() -> None:
    for environment in ("development", "test", "production"):
        settings = _settings(environment=environment, cors_origins="*")
        with pytest.raises(SecurityConfigurationError, match="wildcard"):
            settings.validate_security()


def test_production_rejects_debug_mode() -> None:
    settings = _production(debug=True)
    with pytest.raises(SecurityConfigurationError, match="DEBUG"):
        settings.validate_security()


# --------------------------------------------------- TEST ENVIRONMENT ISOLATION


def test_ambient_dotenv_is_ignored_by_the_test_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("APP_NAME=ambient-dotenv\n", encoding="utf-8")
    monkeypatch.delenv("APP_NAME", raising=False)
    monkeypatch.chdir(tmp_path)
    assert Settings().app_name == "TaskForge AI"


def test_explicit_env_file_still_loads(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "explicit.env"
    env_file.write_text("APP_NAME=explicit-dotenv\n", encoding="utf-8")
    assert Settings(_env_file=env_file).app_name == "explicit-dotenv"


def test_get_settings_does_not_read_ambient_dotenv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("APP_NAME=ambient-dotenv\n", encoding="utf-8")
    monkeypatch.delenv("APP_NAME", raising=False)
    get_settings.cache_clear()
    try:
        assert get_settings().app_name == "TaskForge AI"
    finally:
        get_settings.cache_clear()


def test_subprocess_disable_dotenv_ignores_sentinel_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("APP_NAME=sentinel-dotenv\n", encoding="utf-8")
    backend_dir = Path(__file__).resolve().parents[2]
    code = "from app.core.config import Settings; print(Settings().app_name)"
    base_env = os.environ.copy()
    base_env["PYTHONPATH"] = str(backend_dir)
    base_env["ENVIRONMENT"] = "test"

    disabled_env = base_env | {"TASKFORGE_DISABLE_DOTENV": "1"}
    disabled = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=disabled_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert disabled.returncode == 0
    assert "sentinel-dotenv" not in disabled.stdout

    loaded_env = {
        key: value for key, value in base_env.items() if key != "TASKFORGE_DISABLE_DOTENV"
    }
    loaded = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=loaded_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert loaded.returncode == 0
    assert "sentinel-dotenv" in loaded.stdout


def test_account_job_defaults_are_frozen() -> None:
    settings = _settings()
    assert settings.account_job_task_batch_size == 50
    assert settings.account_job_max_jobs_per_run == 5
    assert settings.account_job_lease_seconds == 120
    assert settings.account_job_retry_backoff_seconds == 15
    assert settings.account_job_max_backoff_seconds == 300


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("account_job_task_batch_size", 0),
        ("account_job_task_batch_size", 501),
        ("account_job_max_jobs_per_run", 0),
        ("account_job_max_jobs_per_run", 101),
        ("account_job_lease_seconds", 0),
        ("account_job_lease_seconds", 3601),
        ("account_job_retry_backoff_seconds", 0),
        ("account_job_max_backoff_seconds", 0),
    ],
)
def test_account_job_config_bounds(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


def test_account_job_retry_must_fit_inside_lease() -> None:
    with pytest.raises(ValidationError, match="account_job_max_backoff_seconds"):
        _settings(
            account_job_retry_backoff_seconds=60,
            account_job_max_backoff_seconds=30,
        )
    with pytest.raises(ValidationError, match="account_job_lease_seconds"):
        _settings(
            account_job_lease_seconds=15,
            account_job_retry_backoff_seconds=15,
        )


def test_production_rejects_missing_redis_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TASKFORGE_REDIS_PASSWORD", raising=False)
    settings = Settings(
        _env_file=None,
        environment="production",
        jwt_secret_key=STRONG_SECRET,
        database_url=STRONG_DATABASE_URL,
        cors_origins=PRODUCTION_CORS,
    )
    with pytest.raises(SecurityConfigurationError, match="TASKFORGE_REDIS_PASSWORD"):
        settings.validate_security()


@pytest.mark.parametrize("bad_password", ["", "   ", "\t\n"])
def test_production_rejects_empty_redis_password(bad_password: str) -> None:
    settings = _production(redis_password=bad_password)
    with pytest.raises(SecurityConfigurationError, match="TASKFORGE_REDIS_PASSWORD"):
        settings.validate_security()


@pytest.mark.parametrize(
    "bad_password",
    [
        "redis",
        "taskforge",
        "password",
        "secret",
        "default",
        "placeholder",
        "change-me",
        "changeme",
        "replace-me",
        "replace-with-strong-random-password",
    ],
)
def test_production_rejects_default_or_placeholder_redis_password(bad_password: str) -> None:
    settings = _production(redis_password=bad_password)
    with pytest.raises(SecurityConfigurationError) as excinfo:
        settings.validate_security()
    assert str(excinfo.value) == (
        "TASKFORGE_REDIS_PASSWORD must not use a default or placeholder password in production"
    )


def test_redis_password_error_never_echoes_offending_value() -> None:
    distinctive = "replace-with-unique-sentinel-99887766"
    settings = _production(redis_password=distinctive)
    with pytest.raises(SecurityConfigurationError) as excinfo:
        settings.validate_security()
    assert distinctive not in str(excinfo.value)


def test_prod_alias_rejects_missing_redis_password() -> None:
    settings = _production(environment="prod", redis_password="")
    with pytest.raises(SecurityConfigurationError, match="TASKFORGE_REDIS_PASSWORD"):
        settings.validate_security()


def test_development_and_test_allow_empty_redis_password() -> None:
    for environment in ("development", "test"):
        settings = _settings(environment=environment, redis_password="")
        settings.validate_security()


def test_redis_password_is_secret_str_and_redacted() -> None:
    secret_value = "unique-redis-secret-9876543210zyxwvut"
    settings = _production(redis_password=secret_value)
    assert settings.redis_password.get_secret_value() == secret_value
    assert secret_value not in repr(settings)
    assert secret_value not in str(settings)
    assert secret_value not in str(settings.redis_password)
    assert secret_value not in str(settings.model_dump())
    assert secret_value not in settings.model_dump_json()


def test_redis_password_reads_only_namespaced_env_var(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # 1. Only generic REDIS_PASSWORD set in OS env -> ignored, production fails closed.
    monkeypatch.setenv("REDIS_PASSWORD", STRONG_REDIS_PASSWORD)
    monkeypatch.delenv("TASKFORGE_REDIS_PASSWORD", raising=False)
    settings_only_generic = Settings(
        _env_file=None,
        environment="production",
        jwt_secret_key=STRONG_SECRET,
        database_url=STRONG_DATABASE_URL,
        cors_origins=PRODUCTION_CORS,
    )
    assert settings_only_generic.redis_password.get_secret_value() == ""
    with pytest.raises(SecurityConfigurationError, match="TASKFORGE_REDIS_PASSWORD"):
        settings_only_generic.validate_security()

    # 2. Only generic REDIS_PASSWORD in dotenv file -> also ignored, production fails closed.
    dotenv_generic = tmp_path / ".env.generic"
    dotenv_generic.write_text(f"REDIS_PASSWORD={STRONG_REDIS_PASSWORD}\n", encoding="utf-8")
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    settings_dotenv_generic = Settings(
        _env_file=dotenv_generic,
        environment="production",
        jwt_secret_key=STRONG_SECRET,
        database_url=STRONG_DATABASE_URL,
        cors_origins=PRODUCTION_CORS,
    )
    assert settings_dotenv_generic.redis_password.get_secret_value() == ""
    with pytest.raises(SecurityConfigurationError, match="TASKFORGE_REDIS_PASSWORD"):
        settings_dotenv_generic.validate_security()

    # 3. Namespaced TASKFORGE_REDIS_PASSWORD set alongside wrong REDIS_PASSWORD -> succeeds.
    monkeypatch.setenv("REDIS_PASSWORD", "wrong-global-redis-password")
    monkeypatch.setenv("TASKFORGE_REDIS_PASSWORD", STRONG_REDIS_PASSWORD)
    settings_with_ns = Settings(
        _env_file=None,
        environment="production",
        jwt_secret_key=STRONG_SECRET,
        database_url=STRONG_DATABASE_URL,
        cors_origins=PRODUCTION_CORS,
    )
    assert settings_with_ns.redis_password.get_secret_value() == STRONG_REDIS_PASSWORD
    settings_with_ns.validate_security()


def test_redis_password_model_copy_and_populate_by_name_compatibility() -> None:
    updated_secret = "updated-redis-secret-0123456789abcdef"
    settings = _production()
    copied = settings.model_copy(update={"redis_password": updated_secret})
    assert copied.redis_password.get_secret_value() == updated_secret
    assert updated_secret not in repr(copied)
    assert updated_secret not in str(copied.model_dump())

    # Confirm populate_by_name=True remains intact for other aliased Settings fields.
    other = _settings(runtime_enabled=True, sse_poll_interval_seconds=2.5)
    assert other.runtime_enabled is True
    assert other.sse_poll_interval_seconds == 2.5


def test_redis_clients_extract_real_password() -> None:
    from app.core.redis import RedisClient
    from app.ratelimit.backend import RedisRateLimitBackend

    settings_with_pw = _production(redis_password=STRONG_REDIS_PASSWORD)
    client = RedisClient(settings_with_pw)
    rl_backend = RedisRateLimitBackend(settings_with_pw)
    assert client.client.connection_pool.connection_kwargs["password"] == STRONG_REDIS_PASSWORD
    assert rl_backend._client.connection_pool.connection_kwargs["password"] == STRONG_REDIS_PASSWORD

    settings_without_pw = _settings(redis_password="")
    client_no_pw = RedisClient(settings_without_pw)
    rl_no_pw = RedisRateLimitBackend(settings_without_pw)
    assert client_no_pw.client.connection_pool.connection_kwargs.get("password") is None
    assert rl_no_pw._client.connection_pool.connection_kwargs.get("password") is None
