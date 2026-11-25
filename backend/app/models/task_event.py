"""Append-only task event model with per-run sequence."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class TaskEvent(Base):
    __tablename__ = "task_events"
    __table_args__ = (
        # Run-scoped event sequence (Batch 01 requirement).
        UniqueConstraint("run_id", "sequence_number", name="uk_task_events_run_sequence"),
        ForeignKeyConstraint(
            ["run_id", "task_id"],
            ["execution_runs.id", "execution_runs.task_id"],
            name="fk_task_events_run_task",
            ondelete="CASCADE",
        ),
        Index("idx_task_events_task_id", "task_id"),
        Index("idx_task_events_task_sequence", "task_id", "sequence_number"),
        Index("idx_task_events_run_id", "run_id"),
        Index("idx_task_events_type", "event_type"),
        Index("idx_task_events_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    event_source: Mapped[str] = mapped_column(String(50), nullable=False)
    event_data: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
