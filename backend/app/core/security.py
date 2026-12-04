"""Password hashing and JWT helpers (SECURITY.md 1.x)."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from jose import JWTError, jwt

from app.core.config import Settings
from app.core.exceptions import InvalidTokenError, TokenExpiredError

_hasher = PasswordHasher()

ACCESS_TOKEN_TYPE = "access"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def generate_refresh_token() -> str:
    """Opaque refresh token; only its hash is persisted."""
    return secrets.token_urlsafe(64)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_access_token(settings: Settings, user_id: uuid.UUID, token_version: int) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.access_token_expire_minutes)).timestamp()),
        "jti": str(uuid.uuid4()),
        "type": ACCESS_TOKEN_TYPE,
        "tv": token_version,
    }
    return cast(
        str,
        jwt.encode(
            payload,
            settings.jwt_secret_key.get_secret_value(),
            algorithm=settings.jwt_algorithm,
        ),
    )


def decode_access_token(settings: Settings, token: str) -> dict[str, Any]:
    """Validate signature/expiry/type and return the payload.

    Raises TokenExpiredError for expired tokens and InvalidTokenError otherwise.
    """
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
        )
    except JWTError as exc:
        # python-jose raises ExpiredSignatureError (subclass of JWTError) for exp.
        if exc.__class__.__name__ in {"ExpiredSignatureError", "ExpiredTokenError"}:
            raise TokenExpiredError() from exc
        raise InvalidTokenError() from exc
    if payload.get("type") != ACCESS_TOKEN_TYPE:
        raise InvalidTokenError()
    return payload
