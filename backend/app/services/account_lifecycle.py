"""Account status lifecycle and atomic account-wide session revocation (C-A)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.email import normalize_email
from app.core.exceptions import (
    AccountLockedError,
    ConflictError,
    InvalidCredentialsError,
    InvalidRequestError,
    InvalidStateError,
    InvalidTokenError,
    NotFoundError,
)
from app.core.security import hash_password, verify_password
from app.models.account_lifecycle import AccountAuditEvent, AccountLifecycleJob
from app.models.user import User
from app.repositories.account_lifecycle import AccountLifecycleRepository
from app.repositories.refresh_session import RefreshSessionRepository
from app.repositories.user import UserRepository
from app.schemas.auth import RegisterRequest


@dataclass(frozen=True, slots=True)
class AccountLifecycleResult:
    user_id: uuid.UUID
    action: str
    changed: bool
    old_status: str
    new_status: str
    old_token_version: int
    new_token_version: int
    revoked_session_count: int
    audit_event_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class AccountLifecyclePreview:
    user_id: uuid.UUID
    status: str
    deleted: bool
    active_sessions: int
    unfinished_jobs: int


@dataclass(frozen=True, slots=True)
class AccountCreatePreview:
    email_exists: bool
    would_create: bool
    blocked_reason: str | None = None


class AccountLifecycleService:
    """Transactional account state operations.

    Callers own the transaction boundary. The service performs all mutations
    and flushes them, but never commits; the CLI/tests commit only after the
    service returns and roll back on any exception.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.users = UserRepository(session)
        self.refresh_sessions = RefreshSessionRepository(session)
        self.lifecycle = AccountLifecycleRepository(session)

    async def preview(self, user_id: uuid.UUID) -> AccountLifecyclePreview:
        user = await self.users.get_by_id_any(user_id)
        if user is None:
            raise NotFoundError("User not found")
        return AccountLifecyclePreview(
            user_id=user.id,
            status=user.status,
            deleted=user.deleted_at is not None,
            active_sessions=await self.refresh_sessions.count_active_for_user(user.id),
            unfinished_jobs=await self.lifecycle.count_unfinished_jobs(user.id),
        )

    @staticmethod
    def _validate_create_payload(
        *, email: str, password: str, nickname: str | None
    ) -> tuple[str, str, str | None]:
        try:
            validated = RegisterRequest(
                email=email.strip(),
                password=password,
                nickname=nickname.strip() if nickname is not None and nickname.strip() else None,
            )
        except ValidationError as exc:
            # Never echo raw password values in validation error messages.
            fields = sorted({str(err["loc"][0]) for err in exc.errors() if err.get("loc")})
            raise InvalidRequestError(
                f"Invalid account creation input ({', '.join(fields) or 'validation failed'})"
            ) from None
        return normalize_email(str(validated.email)), validated.password, validated.nickname

    async def preview_create_user(
        self,
        *,
        email: str,
        nickname: str | None = None,
    ) -> AccountCreatePreview:
        normalized_email, _, _ = self._validate_create_payload(
            email=email,
            password="DryRunPlaceholder1",
            nickname=nickname,
        )
        existing = await self.users.get_by_email(normalized_email)
        if existing is not None:
            return AccountCreatePreview(
                email_exists=True,
                would_create=False,
                blocked_reason="email already registered",
            )
        return AccountCreatePreview(email_exists=False, would_create=True, blocked_reason=None)

    async def create_user(
        self,
        *,
        email: str,
        password: str,
        nickname: str | None,
        actor_id: str,
        reason: str,
        operation_id: str | None = None,
    ) -> AccountLifecycleResult:
        normalized_email, valid_password, valid_nickname = self._validate_create_payload(
            email=email,
            password=password,
            nickname=nickname,
        )
        if operation_id:
            existing_event = await self.lifecycle.get_audit_by_operation_id(operation_id)
            if existing_event is not None:
                return await self._replay_create_operation(
                    existing_event,
                    normalized_email=normalized_email,
                    password=valid_password,
                    nickname=valid_nickname,
                    actor_id=actor_id,
                    reason=reason,
                )
        existing = await self.users.get_by_email(normalized_email)
        if existing is not None:
            raise ConflictError("Email already registered")
        try:
            user = await self.users.create(
                email=normalized_email,
                password_hash=hash_password(valid_password),
                nickname=valid_nickname,
            )
        except IntegrityError as exc:
            raise ConflictError("Email already registered") from exc
        try:
            audit = await self.lifecycle.add_audit(
                AccountAuditEvent(
                    user_id=user.id,
                    actor_type="cli",
                    actor_id=actor_id,
                    action="create_user",
                    reason=reason,
                    old_status="active",
                    new_status="active",
                    old_token_version=0,
                    new_token_version=0,
                    revoked_session_count=0,
                    operation_id=operation_id,
                )
            )
        except IntegrityError as exc:
            raise ConflictError("Operation id already used") from exc
        return AccountLifecycleResult(
            user_id=user.id,
            action="create_user",
            changed=True,
            old_status="active",
            new_status="active",
            old_token_version=0,
            new_token_version=0,
            revoked_session_count=0,
            audit_event_id=audit.id,
        )

    async def disable_user(
        self,
        user_id: uuid.UUID,
        *,
        actor_id: str,
        reason: str,
        operation_id: str | None = None,
    ) -> AccountLifecycleResult:
        user = await self._lock_user(user_id)
        self._ensure_not_deleted(user)

        existing = await self._existing_operation(operation_id, user, "disable_user")
        if existing is not None:
            return await self._replayed_result(existing, user.id)
        if user.status == "disabled":
            return self._unchanged_result(user, "disable_user")

        old_status = user.status
        old_version = user.token_version
        user.status = "disabled"
        user.locked_until = None
        revoked = await self.refresh_sessions.revoke_all_for_user(user.id)
        new_version = await self.users.bump_token_version(user.id)
        user.token_version = new_version
        audit = await self.lifecycle.add_audit(
            AccountAuditEvent(
                user_id=user.id,
                actor_type="cli",
                actor_id=actor_id,
                action="disable_user",
                reason=reason,
                old_status=old_status,
                new_status="disabled",
                old_token_version=old_version,
                new_token_version=new_version,
                revoked_session_count=revoked,
                operation_id=operation_id,
            )
        )
        job = await self.lifecycle.add_job(
            AccountLifecycleJob(
                user_id=user.id,
                audit_event_id=audit.id,
                action="cancel_active_tasks",
                status="pending",
            )
        )
        return AccountLifecycleResult(
            user_id=user.id,
            action="disable_user",
            changed=True,
            old_status=old_status,
            new_status="disabled",
            old_token_version=old_version,
            new_token_version=new_version,
            revoked_session_count=revoked,
            audit_event_id=audit.id,
            job_id=job.id,
        )

    async def enable_user(
        self,
        user_id: uuid.UUID,
        *,
        actor_id: str,
        reason: str,
        operation_id: str | None = None,
    ) -> AccountLifecycleResult:
        user = await self._lock_user(user_id)
        self._ensure_not_deleted(user)

        existing = await self._existing_operation(operation_id, user, "enable_user")
        if existing is not None:
            return await self._replayed_result(existing, user.id)
        if await self.lifecycle.count_unfinished_jobs(user.id) > 0:
            raise InvalidStateError("Account has an unfinished cancellation job")
        if user.status == "active":
            return self._unchanged_result(user, "enable_user")
        if user.status != "disabled":
            raise InvalidStateError("Only a disabled account can be enabled")

        old_status = user.status
        old_version = user.token_version
        user.status = "active"
        user.login_fail_count = 0
        user.locked_until = None
        revoked = await self.refresh_sessions.revoke_all_for_user(user.id)
        new_version = await self.users.bump_token_version(user.id)
        user.token_version = new_version
        audit = await self.lifecycle.add_audit(
            AccountAuditEvent(
                user_id=user.id,
                actor_type="cli",
                actor_id=actor_id,
                action="enable_user",
                reason=reason,
                old_status=old_status,
                new_status="active",
                old_token_version=old_version,
                new_token_version=new_version,
                revoked_session_count=revoked,
                operation_id=operation_id,
            )
        )
        return AccountLifecycleResult(
            user_id=user.id,
            action="enable_user",
            changed=True,
            old_status=old_status,
            new_status="active",
            old_token_version=old_version,
            new_token_version=new_version,
            revoked_session_count=revoked,
            audit_event_id=audit.id,
        )

    async def change_password(
        self,
        user: User,
        *,
        old_password: str,
        new_password: str,
        expected_token_version: int,
    ) -> AccountLifecycleResult:
        """Change a password while invalidating every existing credential.

        Argon2 verification and hashing happen before the User row lock. The
        locked re-read then revalidates the account state, token version and
        the exact password hash that was verified, so a concurrent password
        change or credential invalidation cannot be bypassed by this request.
        """
        verified_hash = user.password_hash
        if not verify_password(verified_hash, old_password):
            raise InvalidCredentialsError()
        new_hash = hash_password(new_password)

        locked = await self._lock_user(user.id)
        self._ensure_not_deleted(locked)
        if locked.status == "disabled":
            raise InvalidTokenError()
        if locked.status == "locked" and locked.locked_until is not None:
            if locked.locked_until > datetime.now(UTC):
                raise AccountLockedError()
        if locked.token_version != expected_token_version:
            raise InvalidTokenError()
        if locked.password_hash != verified_hash:
            raise InvalidCredentialsError()

        old_version = locked.token_version
        old_status = locked.status
        locked.password_hash = new_hash
        revoked = await self.refresh_sessions.revoke_all_for_user(locked.id)
        new_version = await self.users.bump_token_version(locked.id)
        locked.token_version = new_version
        audit = await self.lifecycle.add_audit(
            AccountAuditEvent(
                user_id=locked.id,
                actor_type="self",
                actor_id=str(locked.id),
                action="password_change",
                reason="password change",
                old_status=old_status,
                new_status=old_status,
                old_token_version=old_version,
                new_token_version=new_version,
                revoked_session_count=revoked,
            )
        )
        return AccountLifecycleResult(
            user_id=locked.id,
            action="password_change",
            changed=True,
            old_status=old_status,
            new_status=old_status,
            old_token_version=old_version,
            new_token_version=new_version,
            revoked_session_count=revoked,
            audit_event_id=audit.id,
        )

    async def revoke_user_sessions(
        self,
        user_id: uuid.UUID,
        *,
        actor_id: str,
        reason: str,
        operation_id: str | None = None,
    ) -> AccountLifecycleResult:
        user = await self._lock_user(user_id)
        self._ensure_not_deleted(user)

        existing = await self._existing_operation(operation_id, user, "revoke_sessions")
        if existing is not None:
            return await self._replayed_result(existing, user.id)

        old_version = user.token_version
        revoked = await self.refresh_sessions.revoke_all_for_user(user.id)
        new_version = await self.users.bump_token_version(user.id)
        user.token_version = new_version
        audit = await self.lifecycle.add_audit(
            AccountAuditEvent(
                user_id=user.id,
                actor_type="cli",
                actor_id=actor_id,
                action="revoke_sessions",
                reason=reason,
                old_status=user.status,
                new_status=user.status,
                old_token_version=old_version,
                new_token_version=new_version,
                revoked_session_count=revoked,
                operation_id=operation_id,
            )
        )
        return AccountLifecycleResult(
            user_id=user.id,
            action="revoke_sessions",
            changed=True,
            old_status=user.status,
            new_status=user.status,
            old_token_version=old_version,
            new_token_version=new_version,
            revoked_session_count=revoked,
            audit_event_id=audit.id,
        )

    async def _lock_user(self, user_id: uuid.UUID) -> User:
        user = await self.users.get_by_id_for_update(user_id)
        if user is None:
            raise NotFoundError("User not found")
        return user

    @staticmethod
    def _ensure_not_deleted(user: User) -> None:
        if user.deleted_at is not None:
            raise InvalidStateError("Deleted accounts cannot be changed")

    async def _existing_operation(
        self, operation_id: str | None, user: User, action: str
    ) -> AccountAuditEvent | None:
        if not operation_id:
            return None
        event = await self.lifecycle.get_audit_by_operation_id(operation_id)
        if event is None:
            return None
        if event.user_id != user.id or event.action != action:
            raise InvalidStateError("Operation id belongs to another lifecycle action")
        if event.new_token_version != user.token_version:
            # The operation id was already consumed and later lifecycle actions
            # changed the account again. Replaying now would report a stale
            # outcome, so require a fresh explicit operation id.
            raise InvalidStateError("Operation id belongs to a superseded account state")
        return event

    async def _replay_create_operation(
        self,
        event: AccountAuditEvent,
        *,
        normalized_email: str,
        password: str,
        nickname: str | None,
        actor_id: str,
        reason: str,
    ) -> AccountLifecycleResult:
        if event.action != "create_user":
            raise InvalidStateError("Operation id belongs to another lifecycle action")
        user = await self.users.get_by_id_any(event.user_id)
        if user is None:
            raise InvalidStateError("Operation id belongs to a missing account")
        if user.deleted_at is not None or event.new_token_version != user.token_version:
            raise InvalidStateError("Operation id belongs to a superseded account state")
        if (
            normalize_email(user.email) != normalized_email
            or user.nickname != nickname
            or event.actor_id != actor_id
            or event.reason != reason
            or not verify_password(user.password_hash, password)
        ):
            raise InvalidStateError(
                "Operation id already used with different account creation parameters"
            )
        return await self._replayed_result(event, user.id)

    async def _replayed_result(
        self, event: AccountAuditEvent, user_id: uuid.UUID
    ) -> AccountLifecycleResult:
        job = await self.lifecycle.get_job_by_audit_event(event.id)
        return AccountLifecycleResult(
            user_id=user_id,
            action=event.action,
            changed=False,
            old_status=event.old_status,
            new_status=event.new_status,
            old_token_version=event.old_token_version,
            new_token_version=event.new_token_version,
            revoked_session_count=event.revoked_session_count,
            audit_event_id=event.id,
            job_id=job.id if job is not None else None,
            replayed=True,
        )

    @staticmethod
    def _unchanged_result(user: User, action: str) -> AccountLifecycleResult:
        return AccountLifecycleResult(
            user_id=user.id,
            action=action,
            changed=False,
            old_status=user.status,
            new_status=user.status,
            old_token_version=user.token_version,
            new_token_version=user.token_version,
            revoked_session_count=0,
        )


__all__ = [
    "AccountLifecyclePreview",
    "AccountLifecycleResult",
    "AccountLifecycleService",
]
