"""Authentication service: registration, login, refresh rotation, logout."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.email import normalize_email
from app.core.exceptions import (
    AccountLockedError,
    ConflictError,
    InvalidCredentialsError,
    InvalidTokenError,
    RefreshTokenExpiredError,
    TokenReuseDetectedError,
)
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.models.user import User
from app.repositories.refresh_session import RefreshSessionRepository
from app.repositories.user import UserRepository
from app.schemas.auth import LoginResponse, RefreshResponse, UserPublic


def _now() -> datetime:
    return datetime.now(UTC)


class AuthService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.users = UserRepository(session)
        self.refresh_sessions = RefreshSessionRepository(session)

    # -- helpers ----------------------------------------------------------
    async def _issue_token_pair(
        self,
        user: User,
        *,
        family_id: uuid.UUID | None = None,
        device_info: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[str, str]:
        access_token = create_access_token(self.settings, user.id, user.token_version)
        raw_refresh = generate_refresh_token()
        expires_at = _now() + timedelta(days=self.settings.refresh_token_expire_days)
        await self.refresh_sessions.create(
            user_id=user.id,
            family_id=family_id,
            token_hash=hash_refresh_token(raw_refresh),
            expires_at=expires_at,
            device_info=device_info,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return access_token, raw_refresh

    # -- use cases --------------------------------------------------------
    async def register(self, *, email: str, password: str, nickname: str | None) -> User:
        normalized_email = normalize_email(email)
        existing = await self.users.get_by_email(normalized_email)
        if existing is not None:
            raise ConflictError("Email already registered")
        try:
            user = await self.users.create(
                email=normalized_email,
                password_hash=hash_password(password),
                nickname=nickname,
            )
        except IntegrityError as exc:  # unique index race
            raise ConflictError("Email already registered") from exc
        return user

    async def login(
        self,
        *,
        email: str,
        password: str,
        device_info: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> LoginResponse:
        normalized_email = normalize_email(email)
        user = await self.users.get_by_email(normalized_email)
        if user is None or user.status == "disabled":
            raise InvalidCredentialsError()

        if user.status == "locked":
            if user.locked_until is not None and user.locked_until > _now():
                raise AccountLockedError()
            # lockout window elapsed: allow retry and reset on success

        if not verify_password(user.password_hash, password):
            await self.users.register_login_failure(
                user.id,
                max_failures=self.settings.login_max_failures,
                lockout_minutes=self.settings.login_lockout_minutes,
            )
            # Security side effect must survive the raised error (get_db rolls
            # back on exceptions), so commit the counter/lockout explicitly.
            await self.session.commit()
            raise InvalidCredentialsError()

        # Keep the exact hash that was verified as a scalar. The User entity is
        # already in this Session's identity map, so the locked re-read updates
        # that same object; comparing two attributes of the same object would
        # always be equal and could miss a concurrent password change.
        verified_password_hash = user.password_hash

        # Password verification intentionally happens outside the row lock.
        # Re-lock the account and re-check the status/hash before changing any
        # state or creating a session, so a concurrent disable cannot be
        # overwritten by login success.
        locked_user = await self.users.get_by_id_for_update(user.id)
        if (
            locked_user is None
            or locked_user.deleted_at is not None
            or locked_user.status == "disabled"
            or locked_user.password_hash != verified_password_hash
        ):
            raise InvalidCredentialsError()
        if locked_user.status == "locked":
            if locked_user.locked_until is not None and locked_user.locked_until > _now():
                raise AccountLockedError()

        if not await self.users.register_login_success(locked_user.id):
            raise InvalidCredentialsError()
        # Refresh the ORM view for token_version/values that may have changed.
        await self.session.refresh(locked_user)

        access_token, refresh_token = await self._issue_token_pair(
            locked_user,
            device_info=device_info,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return LoginResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=self.settings.access_token_expire_minutes * 60,
            user=UserPublic.model_validate(locked_user),
        )

    async def refresh(self, *, raw_refresh_token: str) -> RefreshResponse:
        token_hash = hash_refresh_token(raw_refresh_token)
        # Read the owner without a lock, then take locks in the canonical
        # User -> RefreshSession order. This prevents a refresh from waiting on
        # a session row while a disable transaction holds the user row.
        session_snapshot = await self.refresh_sessions.get_by_hash(token_hash)
        if session_snapshot is None:
            raise InvalidTokenError()

        user = await self.users.get_by_id_for_update(session_snapshot.user_id)
        if user is None or user.deleted_at is not None or user.status == "disabled":
            raise InvalidTokenError()

        session_row = await self.refresh_sessions.get_by_hash_for_update(token_hash)
        if session_row is None or session_row.user_id != user.id:
            raise InvalidTokenError()

        now = _now()
        if session_row.revoked_at is not None:
            raise InvalidTokenError()
        if session_row.expires_at <= now:
            raise RefreshTokenExpiredError()

        if session_row.rotated_at is not None:
            grace = timedelta(seconds=self.settings.refresh_rotation_grace_seconds)
            if now - session_row.rotated_at <= grace:
                # Concurrent refresh inside the grace window: issue a fresh pair
                # instead of flagging theft. We never persist plaintext tokens,
                # so "return the same successor" is replaced by safe re-rotation.
                access_token, refresh_token = await self._issue_token_pair(
                    user,
                    family_id=session_row.family_id,
                    device_info=session_row.device_info,
                )
                return RefreshResponse(
                    access_token=access_token,
                    refresh_token=refresh_token,
                    expires_in=self.settings.access_token_expire_minutes * 60,
                )
            # Outside grace window: replay of a rotated token => theft.
            await self.refresh_sessions.revoke_all_for_user(user.id)
            await self.users.bump_token_version(user.id)
            # Persist revocation before raising so get_db's rollback cannot undo it.
            await self.session.commit()
            raise TokenReuseDetectedError()

        # Normal rotation.
        await self.refresh_sessions.mark_rotated(session_row)
        access_token, refresh_token = await self._issue_token_pair(
            user,
            family_id=session_row.family_id,
            device_info=session_row.device_info,
        )
        return RefreshResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=self.settings.access_token_expire_minutes * 60,
        )

    async def logout(self, *, raw_refresh_token: str) -> None:
        """Refresh-only logout: revoke the token's entire Session Family.

        The operation intentionally accepts valid, expired, rotated, already
        revoked, or nonexistent tokens and exposes no existence signal to the
        caller. An existing row is enough to identify the family; a rotated or
        expired token can therefore revoke its unrevoked successors. The User
        lock preserves the same User -> RefreshSession serialization as refresh
        rotation. A single-family logout does not bump token_version, so an
        already-issued Access Token remains valid until its normal expiry.
        """
        token_hash = hash_refresh_token(raw_refresh_token)
        session_snapshot = await self.refresh_sessions.get_by_hash(token_hash)
        if session_snapshot is None:
            return

        user = await self.users.get_by_id_for_update(session_snapshot.user_id)
        if user is None:
            return

        session_row = await self.refresh_sessions.get_by_hash_for_update(token_hash)
        if session_row is None or session_row.user_id != user.id:
            return
        await self.refresh_sessions.revoke_family(user.id, session_row.family_id)

    async def bump_token_version(self, user_id: uuid.UUID) -> int:
        """Invalidate all access tokens for the user (password change / forced logout)."""
        return await self.users.bump_token_version(user_id)
