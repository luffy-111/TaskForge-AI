"""Tests for production public registration governance (TASKFORGE_PUBLIC_REGISTRATION_ENABLED)."""

from __future__ import annotations

import httpx
import pytest

from app.api.deps import get_db, get_settings
from app.core.config import Settings
from app.main import create_app

STRONG_SECRET = "reg-test-secret-0123456789abcdef0123456789abcdef"
STRONG_DB = "postgresql+asyncpg://app:strong-password-123@postgres:5432/taskforge"
STRONG_REDIS = "reg-redis-password-0123456789abcdef"


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "environment": "production",
        "jwt_secret_key": STRONG_SECRET,
        "database_url": STRONG_DB,
        "redis_password": STRONG_REDIS,
        "cors_origins": "",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_public_registration_defaults_by_environment() -> None:
    assert _settings(environment="production").is_public_registration_enabled is False
    assert _settings(environment="prod").is_public_registration_enabled is False
    assert _settings(environment="development").is_public_registration_enabled is True
    assert _settings(environment="test").is_public_registration_enabled is True


def test_public_registration_explicit_override() -> None:
    assert (
        _settings(
            environment="production", public_registration_enabled=False
        ).is_public_registration_enabled
        is False
    )
    assert (
        _settings(
            environment="production", public_registration_enabled=True
        ).is_public_registration_enabled
        is True
    )
    assert (
        _settings(
            environment="development", public_registration_enabled=False
        ).is_public_registration_enabled
        is False
    )


async def test_register_endpoint_returns_403_when_disabled_in_production() -> None:
    settings = _settings(environment="production")
    app = create_app(settings)

    class _NoQuerySession:
        async def execute(self, *_args: object, **_kwargs: object) -> object:
            raise AssertionError("DB should not be queried when registration is disabled")

    async def _fake_db() -> object:
        return _NoQuerySession()

    app.dependency_overrides[get_db] = _fake_db
    app.dependency_overrides[get_settings] = lambda: settings
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "blocked-user@example.com",
                "password": "ValidPassword123",
                "nickname": "Blocked",
            },
        )
    assert response.status_code == 403
    body = response.json()
    assert body["code"] == 40301
    assert "disabled" in body["message"].lower()


@pytest.mark.parametrize("env_value,expected", [("false", False), ("true", True)])
def test_public_registration_reads_namespaced_env_var(
    monkeypatch: pytest.MonkeyPatch,
    env_value: str,
    expected: bool,
) -> None:
    monkeypatch.setenv("TASKFORGE_PUBLIC_REGISTRATION_ENABLED", env_value)
    s = Settings(
        _env_file=None,
        environment="production",
        jwt_secret_key=STRONG_SECRET,
        database_url=STRONG_DB,
        redis_password=STRONG_REDIS,
        cors_origins="",
    )
    assert s.is_public_registration_enabled is expected
