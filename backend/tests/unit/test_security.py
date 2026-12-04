"""Unit tests for password hashing and JWT helpers."""

from __future__ import annotations

import uuid

import pytest
from jose import jwt

from app.core.config import Settings
from app.core.exceptions import InvalidTokenError, TokenExpiredError
from app.core.security import (
    create_access_token,
    decode_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)

SECRET = "unit-test-secret-0123456789abcdef0123456789abcdef"


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {"jwt_secret_key": SECRET, "environment": "test"}
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


def test_password_hash_roundtrip() -> None:
    hashed = hash_password("Password123")
    assert hashed != "Password123"
    assert verify_password(hashed, "Password123") is True
    assert verify_password(hashed, "WrongPassword1") is False


def test_password_hash_is_salted() -> None:
    assert hash_password("Password123") != hash_password("Password123")


def test_access_token_contains_version() -> None:
    settings = _settings()
    user_id = uuid.uuid4()
    token = create_access_token(settings, user_id, token_version=3)
    payload = decode_access_token(settings, token)
    assert payload["sub"] == str(user_id)
    assert payload["tv"] == 3
    assert payload["type"] == "access"


def test_expired_token_rejected() -> None:
    settings = _settings(access_token_expire_minutes=-1)
    token = create_access_token(settings, uuid.uuid4(), token_version=0)
    with pytest.raises(TokenExpiredError):
        decode_access_token(settings, token)


def test_tampered_token_rejected() -> None:
    settings = _settings()
    token = create_access_token(settings, uuid.uuid4(), token_version=0)
    with pytest.raises(InvalidTokenError):
        decode_access_token(settings, token + "tamper")


def test_wrong_token_type_rejected() -> None:
    settings = _settings()
    payload = {"sub": str(uuid.uuid4()), "type": "refresh", "tv": 0}
    token = jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(settings, token)


def test_refresh_token_is_opaque_and_hashed() -> None:
    token_a = generate_refresh_token()
    token_b = generate_refresh_token()
    assert token_a != token_b
    assert hash_refresh_token(token_a) == hash_refresh_token(token_a)
    assert hash_refresh_token(token_a) != hash_refresh_token(token_b)
    assert token_a not in hash_refresh_token(token_a)
