"""Startup fail-closed tests for runtime security configuration.

These tests never open a database, Redis, or Provider connection: validation is
the first statement in the lifespan, before any resource is constructed.
"""

from __future__ import annotations

import pytest
from starlette.middleware.cors import CORSMiddleware

from app.core.config import SecurityConfigurationError, Settings
from app.main import create_app

STRONG_SECRET = "startup-test-secret-0123456789abcdef0123456789abcdef"
STRONG_DATABASE_URL = "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge"
PRODUCTION_CORS = "https://app.example.com"


def _production(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "environment": "production",
        "jwt_secret_key": STRONG_SECRET,
        "database_url": STRONG_DATABASE_URL,
        "cors_origins": PRODUCTION_CORS,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


async def _start(settings: Settings) -> None:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pass


async def test_invalid_jwt_secret_fails_before_any_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed: list[str] = []

    def _record_database(*_args: object, **_kwargs: object) -> None:
        constructed.append("database")

    monkeypatch.setattr("app.main.Database", _record_database)
    secret = "short-but-distinctive-secret"
    settings = _production(jwt_secret_key=secret)

    with pytest.raises(SecurityConfigurationError) as excinfo:
        await _start(settings)

    assert constructed == []
    assert secret not in str(excinfo.value)


async def test_invalid_production_cors_fails_startup() -> None:
    settings = _production(cors_origins="http://insecure.example.com")
    with pytest.raises(SecurityConfigurationError, match="https"):
        await _start(settings)


async def test_production_disabled_body_limit_fails_before_any_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed: list[str] = []

    def _record_database(*_args: object, **_kwargs: object) -> None:
        constructed.append("database")

    monkeypatch.setattr("app.main.Database", _record_database)
    settings = _production(body_limit_enabled=False)

    with pytest.raises(SecurityConfigurationError, match="BODY_LIMIT_ENABLED"):
        await _start(settings)

    assert constructed == []


async def test_prod_alias_disabled_body_limit_fails_before_any_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed: list[str] = []

    def _record_database(*_args: object, **_kwargs: object) -> None:
        constructed.append("database")

    monkeypatch.setattr("app.main.Database", _record_database)
    settings = _production(environment="prod", body_limit_enabled=False)

    with pytest.raises(SecurityConfigurationError, match="BODY_LIMIT_ENABLED"):
        await _start(settings)

    assert constructed == []


async def test_production_disabled_rate_limit_fails_before_any_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed: list[str] = []

    def _record_database(*_args: object, **_kwargs: object) -> None:
        constructed.append("database")

    monkeypatch.setattr("app.main.Database", _record_database)
    settings = _production(rate_limit_enabled=False)

    with pytest.raises(SecurityConfigurationError, match="RATE_LIMIT_ENABLED"):
        await _start(settings)

    assert constructed == []


async def test_production_cors_loopback_alias_fails_startup() -> None:
    for origin in (
        "https://localhost.",
        "https://127.0.0.1.",
        "https://0.0.0.0",
        "https://[::ffff:127.0.0.1]",
    ):
        settings = _production(cors_origins=origin)
        with pytest.raises(SecurityConfigurationError, match="CORS_ORIGINS"):
            await _start(settings)


async def test_database_query_credential_override_fails_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed: list[str] = []

    def _record_database(*_args: object, **_kwargs: object) -> None:
        constructed.append("database")

    monkeypatch.setattr("app.main.Database", _record_database)
    settings = _production(
        database_url=(
            "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge"
            "?user=taskforge&password=taskforge"
        )
    )
    with pytest.raises(SecurityConfigurationError, match="DATABASE_URL"):
        await _start(settings)
    assert constructed == []


async def test_fragment_database_override_fails_before_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed: list[str] = []

    def _record_database(*_args: object, **_kwargs: object) -> None:
        constructed.append("database")

    monkeypatch.setattr("app.main.Database", _record_database)
    settings = _production(
        database_url=(
            "postgresql+asyncpg://app:strong-password-123@db:5432/taskforge"
            "#?host=evil&database=taskforge"
        )
    )
    with pytest.raises(SecurityConfigurationError, match="fragment"):
        await _start(settings)
    assert constructed == []


async def test_invalid_production_database_fails_startup() -> None:
    settings = _production(
        database_url="postgresql+asyncpg://taskforge:taskforge@db:5432/taskforge"
    )
    with pytest.raises(SecurityConfigurationError, match="DATABASE_URL"):
        await _start(settings)


async def test_missing_environment_fails_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    settings = Settings(_env_file=None, jwt_secret_key=STRONG_SECRET)
    with pytest.raises(SecurityConfigurationError, match="ENVIRONMENT"):
        await _start(settings)


def test_valid_production_configuration_passes_validation() -> None:
    settings = _production()
    settings.validate_security()


def test_production_cors_middleware_uses_the_validated_origin_list() -> None:
    settings = _production(cors_origins="https://app.example.com")
    settings.validate_security()

    app = create_app(settings)
    middleware = next(item for item in app.user_middleware if item.cls is CORSMiddleware)
    assert middleware.kwargs["allow_origins"] == settings.cors_origins_list
    assert middleware.kwargs.get("allow_origin_regex") is None
    assert middleware.kwargs["allow_credentials"] is True


def test_development_configuration_passes_validation() -> None:
    settings = Settings(
        _env_file=None,
        environment="development",
        jwt_secret_key=STRONG_SECRET,
        cors_origins="http://localhost:5173",
    )
    settings.validate_security()


def test_test_configuration_passes_validation() -> None:
    settings = Settings(
        _env_file=None,
        environment="test",
        jwt_secret_key=STRONG_SECRET,
        cors_origins="http://testserver",
    )
    settings.validate_security()
