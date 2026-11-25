"""Unit tests for checkpoint DSN conversion and namespaced settings."""

from __future__ import annotations

from urllib.parse import quote

import pytest
from psycopg.conninfo import conninfo_to_dict
from pydantic import ValidationError

from app.agent.checkpoint import build_libpq_conninfo
from app.core.config import Settings


def test_special_character_password_is_escaped_not_substituted() -> None:
    password = "p@ss:word /?#%+\\'\""
    username = "task forge"
    encoded_url = (
        f"postgresql+asyncpg://{quote(username, safe='')}:{quote(password, safe='')}"
        "@localhost:5432/taskforge"
    )
    info = conninfo_to_dict(build_libpq_conninfo(encoded_url))
    assert info["password"] == password
    assert info["user"] == username
    assert info["host"] == "localhost"
    assert info["dbname"] == "taskforge"


def test_standard_libpq_query_parameters_are_forwarded() -> None:
    info = conninfo_to_dict(
        build_libpq_conninfo(
            "postgresql+asyncpg://u:p@db:5432/taskforge?sslmode=require&connect_timeout=5"
        )
    )
    assert info["sslmode"] == "require"
    assert info["connect_timeout"] == "5"


def test_asyncpg_specific_query_parameter_is_rejected() -> None:
    with pytest.raises(ValueError, match="statement_cache_size"):
        build_libpq_conninfo("postgresql+asyncpg://u:p@db:5432/taskforge?statement_cache_size=0")


def test_non_postgres_driver_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unsupported database driver"):
        build_libpq_conninfo("sqlite+aiosqlite:///taskforge.db")


def test_missing_host_is_rejected() -> None:
    with pytest.raises(ValueError, match="must include a host"):
        build_libpq_conninfo("postgresql+asyncpg://u:p@/taskforge")


def test_checkpoint_settings_use_taskforge_environment_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TASKFORGE_CHECKPOINT_ENABLED", "false")
    monkeypatch.setenv("TASKFORGE_CHECKPOINT_POOL_MIN_SIZE", "2")
    monkeypatch.setenv("TASKFORGE_CHECKPOINT_POOL_MAX_SIZE", "6")
    monkeypatch.setenv("TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP", "true")
    settings = Settings(_env_file=None)
    assert settings.checkpoint_enabled is False
    assert settings.checkpoint_pool_min_size == 2
    assert settings.checkpoint_pool_max_size == 6
    assert settings.checkpoint_setup_on_startup is True


def test_checkpoint_settings_validate_bounds() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, checkpoint_pool_min_size=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, checkpoint_pool_min_size=5, checkpoint_pool_max_size=4)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, checkpoint_lock_timeout_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, checkpoint_statement_timeout_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, checkpoint_retention_days=0)
