"""工具调用模型：逻辑调用、能力快照、参数绑定与审计。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, utcnow


class ToolCall(Base, TimestampMixin):
    __tablename__ = "tool_calls"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'timeout', 'uncertain')",
            name="ck_tool_calls_status",
        ),
        CheckConstraint(
            "risk_level IN ('low', 'medium', 'high', 'critical')",
            name="ck_tool_calls_risk_level",
        ),
        CheckConstraint("retry_count >= 0", name="ck_tool_calls_retry_count"),
        CheckConstraint("retry_count <= max_retries", name="ck_tool_calls_retry_budget"),
        CheckConstraint("max_retries >= 0", name="ck_tool_calls_max_retries"),
        CheckConstraint("timeout_seconds > 0", name="ck_tool_calls_timeout"),
        CheckConstraint("lease_generation >= 0", name="ck_tool_calls_lease_generation"),
        CheckConstraint("length(request_hash) = 64", name="ck_tool_calls_request_hash"),
        UniqueConstraint("run_id", "logical_call_id", name="uk_tool_calls_run_logical"),
        # approvals 通过该组合键绑定准确的工具、Run 与参数。
        UniqueConstraint("id", "run_id", "request_hash", name="uk_tool_calls_id_run_request_hash"),
        Index(
            "uk_tool_calls_idempotency_key",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index(
            "idx_tool_calls_cross_run_key",
            "cross_run_idempotency_key",
            postgresql_where=text("cross_run_idempotency_key IS NOT NULL"),
        ),
        Index("idx_tool_calls_run_id", "run_id"),
        Index("idx_tool_calls_step_id", "step_id"),
        Index("idx_tool_calls_tool_name", "tool_name"),
        Index("idx_tool_calls_status", "status"),
        ForeignKeyConstraint(
            ["step_id", "run_id"],
            ["execution_steps.id", "execution_steps.run_id"],
            name="fk_tool_calls_step_run",
            ondelete="SET NULL (step_id)",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("execution_runs.id", ondelete="CASCADE"), nullable=False
    )
    step_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    logical_call_id: Mapped[str] = mapped_column(String(100), nullable=False)
    model_tool_call_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    tool_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cross_run_idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    input_params: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    retry_policy: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    risk_level: Mapped[str] = mapped_column(String(20), nullable=False, default="low")
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    supports_idempotency: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    lease_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
