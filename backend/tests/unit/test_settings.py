"""Unit tests for Settings."""

from __future__ import annotations

import pytest

from app.core.config import _DEFAULT_SECRET, Settings


def test_defaults_and_cors_parsing() -> None:
    settings = Settings(_env_file=None, cors_origins="http://a, http://b")
    assert settings.cors_origins_list == ["http://a", "http://b"]
    assert settings.access_token_expire_minutes == 15
    assert settings.refresh_token_expire_days == 7


def test_production_rejects_default_secret() -> None:
    settings = Settings(_env_file=None, environment="production", jwt_secret_key=_DEFAULT_SECRET)
    with pytest.raises(RuntimeError):
        settings.validate_for_production()


def test_production_rejects_short_secret() -> None:
    settings = Settings(_env_file=None, environment="production", jwt_secret_key="short")
    with pytest.raises(RuntimeError):
        settings.validate_for_production()


def test_production_rejects_default_credentials() -> None:
    settings = Settings(
        _env_file=None,
        environment="production",
        jwt_secret_key="x" * 64,
        database_url="postgresql+asyncpg://taskforge:taskforge@db:5432/taskforge",
    )
    with pytest.raises(RuntimeError):
        settings.validate_for_production()


def test_production_accepts_safe_config() -> None:
    settings = Settings(
        _env_file=None,
        environment="production",
        jwt_secret_key="x" * 64,
        database_url="postgresql+asyncpg://app:strongpw@db:5432/taskforge",
    )
    settings.validate_for_production()
