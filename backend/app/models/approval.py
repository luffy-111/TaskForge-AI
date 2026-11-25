"""审批模型：绑定 Task/Run/User/ToolCall 与精确参数哈希。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, utcnow


class Approval(Base, TimestampMixin):
    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(
            "risk_level IN ('low', 'medium', 'high', 'critical')",
            name="ck_approvals_risk_level",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'expired')",
            name="ck_approvals_status",
        ),
        CheckConstraint("version >= 0", name="ck_approvals_version"),
        CheckConstraint("expires_at > created_at", name="ck_approvals_expiry"),
        CheckConstraint("length(request_hash) = 64", name="ck_approvals_request_hash"),
        CheckConstraint(
            "(status = 'pending' AND decided_at IS NULL) OR "
            "(status IN ('approved', 'rejected', 'expired') AND decided_at IS NOT NULL)",
            name="ck_approvals_decision_consistency",
        ),
        ForeignKeyConstraint(
            ["run_id", "task_id"],
            ["execution_runs.id", "execution_runs.task_id"],
            name="fk_approvals_run_task",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["task_id", "user_id"],
            ["tasks.id", "tasks.user_id"],
            name="fk_approvals_task_user",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tool_call_id", "run_id", "request_hash"],
            ["tool_calls.id", "tool_calls.run_id", "tool_calls.request_hash"],
            name="fk_approvals_tool_call_params",
        ),
        Index(
            "uk_approvals_run_tool_type",
            "run_id",
            "tool_call_id",
            "approval_type",
            unique=True,
            postgresql_where=text("tool_call_id IS NOT NULL"),
        ),
        Index("idx_approvals_task_id", "task_id"),
        Index("idx_approvals_run_id", "run_id"),
        Index("idx_approvals_user_id", "user_id"),
        Index("idx_approvals_user_status", "user_id", "status"),
        Index("idx_approvals_status_expires", "status", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    tool_call_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    approval_type: Mapped[str] = mapped_column(String(50), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    risk_level: Mapped[str] = mapped_column(String(20), nullable=False)
    request_data: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
