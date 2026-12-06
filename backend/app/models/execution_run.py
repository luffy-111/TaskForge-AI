"""Execution run model with execution lease, fencing token and optimistic locking."""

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


class ExecutionRun(Base):
    __tablename__ = "execution_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'waiting_approval', "
            "'completed', 'failed', 'cancelled')",
            name="ck_execution_runs_status",
        ),
        CheckConstraint("retry_count >= 0", name="ck_execution_runs_retry_count"),
        CheckConstraint("replan_count >= 0", name="ck_execution_runs_replan_count"),
        CheckConstraint("lease_generation >= 0", name="ck_execution_runs_lease_generation"),
        CheckConstraint("last_event_sequence >= 0", name="ck_execution_runs_last_event_sequence"),
        CheckConstraint("event_history_floor >= 0", name="ck_execution_runs_event_history_floor"),
        CheckConstraint(
            "tool_logs_cleared_count >= 0 AND tool_logs_retained_count >= 0",
            name="ck_execution_runs_tool_history_counts",
        ),
        UniqueConstraint("task_id", "run_number", name="uk_execution_runs_task_run_number"),
        UniqueConstraint("id", "task_id", name="uk_execution_runs_id_task"),
        Index("uk_execution_runs_thread_id", "thread_id", unique=True),
        Index("idx_execution_runs_task_id", "task_id"),
        Index("idx_execution_runs_task_number", "task_id", "run_number"),
        Index("idx_execution_runs_status", "status"),
        # 冻结状态机下，一个 Task 同时最多一个活动 Run。
        Index(
            "uk_execution_runs_active_task",
            "task_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running', 'waiting_approval')"),
        ),
        Index(
            "idx_execution_runs_recovery",
            "status",
            "lease_expires_at",
            postgresql_where=text("status IN ('pending', 'running', 'waiting_approval')"),
        ),
        Index(
            "idx_execution_runs_terminal_completed",
            "completed_at",
            postgresql_where=text("status IN ('completed', 'failed', 'cancelled')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    run_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    thread_id: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    current_step_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    replan_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_usage: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Execution lease & fencing -------------------------------------------------
    execution_owner: Mapped[str | None] = mapped_column(String(100), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Monotonic fence incremented on every lease acquisition. All execution-side
    # writes MUST be guarded by (execution_owner, lease_generation) so a stale
    # executor holding an expired lease cannot mutate state after takeover.
    lease_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Per-run event sequence allocator (atomic) --------------------------------
    last_event_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Retention: once persisted events are purged, floor is the first sequence
    # that is no longer guaranteed to be readable (last_event_sequence + 1).
    event_history_floor: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # Retention markers are written only after the corresponding purge succeeds.
    checkpoint_deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    tool_logs_cleared_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    tool_logs_cleared_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    tool_logs_retained_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    # Optimistic locking --------------------------------------------------------
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
