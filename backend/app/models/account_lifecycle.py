"""Account lifecycle audit and cancellation-job models (Phase 03-C C-A)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class AccountAuditEvent(Base):
    """Immutable audit record for an administrative account lifecycle action."""

    __tablename__ = "account_audit_events"
    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('cli', 'system', 'self')",
            name="ck_account_audit_actor_type",
        ),
        CheckConstraint(
            "action IN ('create_user', 'disable_user', 'enable_user', 'revoke_sessions', "
            "'password_change', 'reconcile_disabled')",
            name="ck_account_audit_action",
        ),
        CheckConstraint(
            "old_status IN ('active', 'locked', 'disabled') "
            "AND new_status IN ('active', 'locked', 'disabled')",
            name="ck_account_audit_status",
        ),
        CheckConstraint(
            "old_token_version >= 0 AND new_token_version >= old_token_version",
            name="ck_account_audit_token_version",
        ),
        CheckConstraint(
            "revoked_session_count >= 0",
            name="ck_account_audit_revoked_count",
        ),
        Index("idx_account_audit_user_created", "user_id", "created_at"),
        Index("uk_account_audit_operation", "operation_id", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    actor_type: Mapped[str] = mapped_column(String(20), nullable=False, default="cli")
    actor_id: Mapped[str] = mapped_column(String(200), nullable=False)
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    old_status: Mapped[str] = mapped_column(String(20), nullable=False)
    new_status: Mapped[str] = mapped_column(String(20), nullable=False)
    old_token_version: Mapped[int] = mapped_column(Integer, nullable=False)
    new_token_version: Mapped[int] = mapped_column(Integer, nullable=False)
    revoked_session_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    operation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class AccountLifecycleJob(Base):
    """Durable work item created with a disable transition and consumed by C-C."""

    __tablename__ = "account_lifecycle_jobs"
    __table_args__ = (
        CheckConstraint(
            "action = 'cancel_active_tasks'",
            name="ck_account_jobs_action",
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_account_jobs_status",
        ),
        CheckConstraint("attempts >= 0", name="ck_account_jobs_attempts"),
        CheckConstraint("lease_generation >= 0", name="ck_account_jobs_lease_generation"),
        UniqueConstraint("audit_event_id", name="uk_account_jobs_audit_event"),
        Index("idx_account_jobs_user_status", "user_id", "status"),
        Index(
            "uk_account_jobs_unfinished",
            "user_id",
            "action",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running', 'failed')"),
        ),
        Index(
            "idx_account_jobs_due",
            "next_attempt_at",
            "created_at",
            "id",
            postgresql_where=text("status IN ('pending', 'failed')"),
        ),
        Index(
            "idx_account_jobs_lease",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    audit_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("account_audit_events.id", ondelete="CASCADE"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(30), nullable=False, default="cancel_active_tasks")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    claimed_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    lease_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
