"""Task model (user-submitted objective)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, utcnow


class Task(Base, TimestampMixin):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'waiting_approval', "
            "'completed', 'failed', 'cancelled')",
            name="ck_tasks_status",
        ),
        CheckConstraint("total_tokens >= 0", name="ck_tasks_total_tokens"),
        CheckConstraint("total_cost IS NULL OR total_cost >= 0", name="ck_tasks_total_cost"),
        CheckConstraint(
            "cost_status IN ('unknown', 'unpriced', 'estimated', 'actual')",
            name="ck_tasks_cost_status",
        ),
        CheckConstraint(
            "(cost_status IN ('unknown', 'unpriced') AND total_cost IS NULL) OR "
            "(cost_status IN ('estimated', 'actual') AND total_cost IS NOT NULL)",
            name="ck_tasks_cost_consistency",
        ),
        CheckConstraint(
            "idempotency_fingerprint IS NULL OR length(idempotency_fingerprint) = 64",
            name="ck_tasks_idempotency_fingerprint",
        ),
        UniqueConstraint("user_id", "idempotency_key", name="uk_tasks_user_idempotency"),
        UniqueConstraint("id", "user_id", name="uk_tasks_id_user"),
        ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["conversations.id", "conversations.user_id"],
            name="fk_tasks_conversation_owner",
            ondelete="SET NULL (conversation_id)",
        ),
        Index("idx_tasks_user_id", "user_id", postgresql_where="deleted_at IS NULL"),
        Index("idx_tasks_user_status", "user_id", "status", postgresql_where="deleted_at IS NULL"),
        Index(
            "idx_tasks_user_created", "user_id", "created_at", postgresql_where="deleted_at IS NULL"
        ),
        Index("idx_tasks_status", "status", postgresql_where="deleted_at IS NULL"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    config: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    acceptance_criteria: Mapped[dict[str, object] | list[object] | None] = mapped_column(
        JSONB, nullable=True
    )
    final_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_cost: Mapped[Decimal | None] = mapped_column(Numeric(10, 6), nullable=True, default=None)
    cost_status: Mapped[str] = mapped_column(String(20), nullable=False, default="unknown")
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    idempotency_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
