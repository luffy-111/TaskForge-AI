"""执行步骤模型（逻辑步骤 + 计划版本 + 物理尝试计数）。"""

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
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, utcnow


class ExecutionStep(Base, TimestampMixin):
    __tablename__ = "execution_steps"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'skipped')",
            name="ck_execution_steps_status",
        ),
        CheckConstraint("plan_version >= 1", name="ck_execution_steps_plan_version"),
        CheckConstraint("step_index >= 0", name="ck_execution_steps_step_index"),
        CheckConstraint("attempt_count >= 0", name="ck_execution_steps_attempt_count"),
        UniqueConstraint(
            "run_id", "plan_version", "step_index", name="uk_execution_steps_run_plan_index"
        ),
        UniqueConstraint(
            "run_id", "plan_version", "logical_id", name="uk_execution_steps_run_plan_logical"
        ),
        # 组合外键目标：tool_calls(step_id, run_id) 必须引用同一 Run。
        UniqueConstraint("id", "run_id", name="uk_execution_steps_id_run"),
        Index("idx_execution_steps_run_status", "run_id", "status"),
        Index("idx_execution_steps_run_plan", "run_id", "plan_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("execution_runs.id", ondelete="CASCADE"), nullable=False
    )
    logical_id: Mapped[str] = mapped_column(String(100), nullable=False)
    plan_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    step_type: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    input_data: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    output_data: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    depends_on: Mapped[list[uuid.UUID] | None] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=True
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
