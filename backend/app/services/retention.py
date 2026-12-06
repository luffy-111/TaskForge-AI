"""Bounded data retention for events, tool logs and checkpoints (C-D).

All eligibility checks use terminal Task/Run rows from PostgreSQL as the
authority. Deletion is idempotent, batched, and never touches Task/Run core
records, final answers, approvals or the event sequence allocator.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import CheckpointManager
from app.core.db_errors import is_contention_error, is_transient_database_error
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall

logger = logging.getLogger(__name__)

EVENT_RETENTION_DAYS = 90
TOOL_LOG_RETENTION_DAYS = 90
CHECKPOINT_RETENTION_DAYS = 30
TERMINAL_STATUSES = ("completed", "failed", "cancelled")
MAX_FAILURE_DETAILS = 20


@dataclass(frozen=True, slots=True)
class RetentionItemFailure:
    """Safe, non-sensitive description of one failed retention item."""

    category: str
    retryable: bool


def failure_category(exc: BaseException) -> str:
    """Classify a failure without exposing driver messages or SQL text."""
    if isinstance(exc, TimeoutError):
        return "timeout"
    if is_contention_error(exc):
        return "database_contention"
    if is_transient_database_error(exc):
        return "database_unavailable"
    return "unexpected_error"


@dataclass(slots=True)
class RetentionStats:
    dry_run: bool
    scanned: int = 0
    eligible: int = 0
    deleted: int = 0
    deleted_rows: int = 0
    skipped: int = 0
    failed: int = 0
    has_more: bool = False
    failures: list[dict[str, object]] = field(default_factory=list)
    failures_truncated: bool = False

    def record_failure(
        self,
        *,
        category: str,
        retryable: bool,
        resource_id: uuid.UUID | str | None = None,
        batch: int | None = None,
    ) -> None:
        if len(self.failures) >= MAX_FAILURE_DETAILS:
            self.failures_truncated = True
            return
        self.failures.append(
            {
                "resource_id": str(resource_id) if resource_id is not None else None,
                "category": category,
                "retryable": retryable,
                "batch": batch,
            }
        )

    def as_payload(self) -> dict[str, object]:
        return {
            "dry_run": self.dry_run,
            "scanned": self.scanned,
            "eligible": self.eligible,
            "deleted": self.deleted,
            "deleted_rows": self.deleted_rows,
            "skipped": self.skipped,
            "failed": self.failed,
            "has_more": self.has_more,
            "failures": list(self.failures),
            "failures_truncated": self.failures_truncated,
        }


def _cutoff(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


def _lease_released() -> Any:
    return or_(
        ExecutionRun.lease_expires_at.is_(None),
        ExecutionRun.lease_expires_at <= func.clock_timestamp(),
    )


def _eligible_candidate_query(cutoff: datetime) -> Any:
    return (
        select(ExecutionRun.id, ExecutionRun.thread_id, ExecutionRun.last_event_sequence)
        .join(Task, Task.id == ExecutionRun.task_id)
        .where(
            ExecutionRun.status.in_(TERMINAL_STATUSES),
            ExecutionRun.completed_at.is_not(None),
            ExecutionRun.completed_at <= cutoff,
            Task.status.in_(TERMINAL_STATUSES),
            _lease_released(),
        )
    )


def _has_tool_calls() -> Any:
    """Runs that never had a ToolCall are not tool-log cleaning work.

    Leaving them in the candidate queue would keep the oldest-first scan
    permanently pinned on marker-less runs and starve runs that do have
    logs once more than ``batch_size`` such rows exist.
    """
    return select(ToolCall.id).where(ToolCall.run_id == ExecutionRun.id).exists()


class EventRetentionService:
    """Delete terminal Run events and advance the SSE history floor atomically."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        retention_days: int = EVENT_RETENTION_DAYS,
    ) -> None:
        self._session_factory = session_factory
        self._retention_days = retention_days

    async def run(
        self, *, apply: bool, batch_size: int = 100, max_batches: int = 10
    ) -> RetentionStats:
        cutoff = _cutoff(self._retention_days)
        stats = RetentionStats(dry_run=not apply)
        for batch_index in range(max_batches):
            async with self._session_factory() as session:
                ids = list(
                    (
                        await session.execute(
                            _eligible_candidate_query(cutoff)
                            .where(
                                ExecutionRun.event_history_floor == 0,
                                ExecutionRun.last_event_sequence > 0,
                            )
                            .order_by(ExecutionRun.completed_at.asc(), ExecutionRun.id.asc())
                            .limit(batch_size)
                        )
                    )
                    .scalars()
                    .all()
                )
                await session.rollback()
            if not ids:
                break
            stats.scanned += len(ids)
            for run_id in ids:
                if not apply:
                    stats.eligible += 1
                    continue
                outcome = await self._clean_run(run_id, cutoff=cutoff)
                if outcome is None:
                    stats.skipped += 1
                elif isinstance(outcome, RetentionItemFailure):
                    stats.failed += 1
                    stats.record_failure(
                        category=outcome.category,
                        retryable=outcome.retryable,
                        resource_id=run_id,
                        batch=batch_index,
                    )
                    logger.warning(
                        "retention item failed",
                        extra={
                            "retention_kind": "events",
                            "resource_id": str(run_id),
                            "category": outcome.category,
                            "retryable": outcome.retryable,
                            "batch": batch_index,
                        },
                    )
                else:
                    stats.eligible += 1
                    stats.deleted += 1
                    stats.deleted_rows += outcome
            async with self._session_factory() as session:
                remaining = (
                    await session.execute(
                        _eligible_candidate_query(cutoff)
                        .where(
                            ExecutionRun.event_history_floor == 0,
                            ExecutionRun.last_event_sequence > 0,
                        )
                        .limit(1)
                    )
                ).first()
                await session.rollback()
            stats.has_more = remaining is not None
            if not apply and stats.has_more:
                break
        return stats

    async def _clean_run(
        self, run_id: uuid.UUID, *, cutoff: datetime
    ) -> int | None | RetentionItemFailure:
        try:
            async with self._session_factory() as session:
                row = (
                    await session.execute(
                        select(ExecutionRun, Task.status.label("task_status"))
                        .join(Task, Task.id == ExecutionRun.task_id)
                        .where(
                            ExecutionRun.id == run_id,
                            ExecutionRun.status.in_(TERMINAL_STATUSES),
                            ExecutionRun.completed_at.is_not(None),
                            ExecutionRun.completed_at <= cutoff,
                            ExecutionRun.event_history_floor == 0,
                            _lease_released(),
                            Task.status.in_(TERMINAL_STATUSES),
                        )
                        .with_for_update(of=ExecutionRun, skip_locked=True)
                    )
                ).first()
                if row is None:
                    await session.rollback()
                    return None
                run: ExecutionRun = row[0]
                floor = run.last_event_sequence + 1
                run.event_history_floor = floor
                run.updated_at = datetime.now(UTC)
                deleted = await session.execute(delete(TaskEvent).where(TaskEvent.run_id == run.id))
                await session.commit()
                return int(cast(CursorResult[Any], deleted).rowcount or 0)
        except Exception as exc:  # noqa: BLE001 - caller records a failed batch item
            return RetentionItemFailure(category=failure_category(exc), retryable=True)


class ToolLogRetentionService:
    """Delete terminal Run tool logs except those still referenced by approvals."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        retention_days: int = TOOL_LOG_RETENTION_DAYS,
    ) -> None:
        self._session_factory = session_factory
        self._retention_days = retention_days

    async def run(
        self, *, apply: bool, batch_size: int = 100, max_batches: int = 10
    ) -> RetentionStats:
        cutoff = _cutoff(self._retention_days)
        stats = RetentionStats(dry_run=not apply)
        for batch_index in range(max_batches):
            async with self._session_factory() as session:
                ids = list(
                    (
                        await session.execute(
                            _eligible_candidate_query(cutoff)
                            .where(
                                ExecutionRun.tool_logs_cleared_at.is_(None),
                                _has_tool_calls(),
                            )
                            .order_by(ExecutionRun.completed_at.asc(), ExecutionRun.id.asc())
                            .limit(batch_size)
                        )
                    )
                    .scalars()
                    .all()
                )
                await session.rollback()
            if not ids:
                break
            stats.scanned += len(ids)
            for run_id in ids:
                if not apply:
                    stats.eligible += 1
                    continue
                outcome = await self._clean_run(run_id, cutoff=cutoff)
                if outcome is None:
                    stats.skipped += 1
                elif isinstance(outcome, RetentionItemFailure):
                    stats.failed += 1
                    stats.record_failure(
                        category=outcome.category,
                        retryable=outcome.retryable,
                        resource_id=run_id,
                        batch=batch_index,
                    )
                    logger.warning(
                        "retention item failed",
                        extra={
                            "retention_kind": "tool_logs",
                            "resource_id": str(run_id),
                            "category": outcome.category,
                            "retryable": outcome.retryable,
                            "batch": batch_index,
                        },
                    )
                else:
                    stats.eligible += 1
                    stats.deleted += 1
                    stats.deleted_rows += outcome[0]
            async with self._session_factory() as session:
                remaining = (
                    await session.execute(
                        _eligible_candidate_query(cutoff)
                        .where(
                            ExecutionRun.tool_logs_cleared_at.is_(None),
                            _has_tool_calls(),
                        )
                        .limit(1)
                    )
                ).first()
                await session.rollback()
            stats.has_more = remaining is not None
            if not apply and stats.has_more:
                break
        return stats

    async def _clean_run(
        self, run_id: uuid.UUID, *, cutoff: datetime
    ) -> tuple[int, int] | None | RetentionItemFailure:
        try:
            async with self._session_factory() as session:
                row = (
                    await session.execute(
                        select(ExecutionRun, Task.status.label("task_status"))
                        .join(Task, Task.id == ExecutionRun.task_id)
                        .where(
                            ExecutionRun.id == run_id,
                            ExecutionRun.status.in_(TERMINAL_STATUSES),
                            ExecutionRun.completed_at.is_not(None),
                            ExecutionRun.completed_at <= cutoff,
                            ExecutionRun.tool_logs_cleared_at.is_(None),
                            _has_tool_calls(),
                            _lease_released(),
                            Task.status.in_(TERMINAL_STATUSES),
                        )
                        .with_for_update(of=ExecutionRun, skip_locked=True)
                    )
                ).first()
                if row is None:
                    await session.rollback()
                    return None
                run: ExecutionRun = row[0]
                total = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(ToolCall)
                            .where(ToolCall.run_id == run.id)
                        )
                    ).scalar_one()
                )
                if total == 0:
                    await session.rollback()
                    return None
                protected = select(Approval.tool_call_id).where(
                    Approval.run_id == run.id,
                    Approval.tool_call_id.is_not(None),
                )
                protected_count = int(
                    (
                        await session.execute(
                            select(func.count(func.distinct(Approval.tool_call_id))).where(
                                Approval.run_id == run.id,
                                Approval.tool_call_id.is_not(None),
                            )
                        )
                    ).scalar_one()
                )
                deleted = await session.execute(
                    delete(ToolCall).where(
                        ToolCall.run_id == run.id,
                        ToolCall.id.not_in(protected),
                    )
                )
                deleted_count = int(cast(CursorResult[Any], deleted).rowcount or 0)
                now = datetime.now(UTC)
                run.tool_logs_cleared_at = now
                run.tool_logs_cleared_count = deleted_count
                run.tool_logs_retained_count = total - deleted_count
                run.updated_at = now
                await session.commit()
                return deleted_count, protected_count
        except Exception as exc:  # noqa: BLE001
            return RetentionItemFailure(category=failure_category(exc), retryable=True)


class CheckpointRetentionService:
    """Delete terminal Run checkpoints through the official saver interface."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        checkpoints: CheckpointManager,
        *,
        retention_days: int = CHECKPOINT_RETENTION_DAYS,
    ) -> None:
        self._session_factory = session_factory
        self._checkpoints = checkpoints
        self._retention_days = retention_days

    async def run(
        self, *, apply: bool, batch_size: int = 50, max_batches: int = 10
    ) -> RetentionStats:
        cutoff = _cutoff(self._retention_days)
        stats = RetentionStats(dry_run=not apply)
        for batch_index in range(max_batches):
            async with self._session_factory() as session:
                ids = list(
                    (
                        await session.execute(
                            _eligible_candidate_query(cutoff)
                            .where(
                                ExecutionRun.checkpoint_deleted_at.is_(None),
                                ExecutionRun.thread_id.is_not(None),
                            )
                            .order_by(ExecutionRun.completed_at.asc(), ExecutionRun.id.asc())
                            .limit(batch_size)
                        )
                    )
                    .scalars()
                    .all()
                )
                await session.rollback()
            if not ids:
                break
            stats.scanned += len(ids)
            for run_id in ids:
                if not apply:
                    stats.eligible += 1
                    continue
                thread_id = await self._claim_candidate(run_id, cutoff=cutoff)
                if thread_id is None:
                    stats.skipped += 1
                    continue
                try:
                    await self._checkpoints.delete_thread(thread_id)
                except Exception as exc:  # noqa: BLE001 - retry on the next run
                    stats.failed += 1
                    stats.record_failure(
                        category="checkpoint_delete_error",
                        retryable=True,
                        resource_id=run_id,
                        batch=batch_index,
                    )
                    logger.warning(
                        "retention item failed",
                        extra={
                            "retention_kind": "checkpoints",
                            "resource_id": str(run_id),
                            "category": "checkpoint_delete_error",
                            "error_class": type(exc).__name__,
                            "retryable": True,
                            "batch": batch_index,
                        },
                    )
                    continue
                try:
                    async with self._session_factory() as session:
                        marked = await session.execute(
                            update(ExecutionRun)
                            .where(
                                ExecutionRun.id == run_id,
                                ExecutionRun.checkpoint_deleted_at.is_(None),
                            )
                            .values(
                                checkpoint_deleted_at=datetime.now(UTC),
                                updated_at=datetime.now(UTC),
                            )
                        )
                        await session.commit()
                        if not cast(CursorResult[Any], marked).rowcount:
                            stats.skipped += 1
                            continue
                except Exception as exc:  # noqa: BLE001 - thread already gone; retry mark
                    stats.failed += 1
                    stats.record_failure(
                        category="checkpoint_marker_error",
                        retryable=True,
                        resource_id=run_id,
                        batch=batch_index,
                    )
                    logger.warning(
                        "retention item failed",
                        extra={
                            "retention_kind": "checkpoints",
                            "resource_id": str(run_id),
                            "category": "checkpoint_marker_error",
                            "error_class": type(exc).__name__,
                            "retryable": True,
                            "batch": batch_index,
                        },
                    )
                    continue
                stats.eligible += 1
                stats.deleted += 1
            async with self._session_factory() as session:
                remaining = (
                    await session.execute(
                        _eligible_candidate_query(cutoff)
                        .where(
                            ExecutionRun.checkpoint_deleted_at.is_(None),
                            ExecutionRun.thread_id.is_not(None),
                        )
                        .limit(1)
                    )
                ).first()
                await session.rollback()
            stats.has_more = remaining is not None
            if not apply and stats.has_more:
                break
        return stats

    async def _claim_candidate(self, run_id: uuid.UUID, *, cutoff: datetime) -> str | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(ExecutionRun.thread_id, Task.status.label("task_status"))
                    .join(Task, Task.id == ExecutionRun.task_id)
                    .where(
                        ExecutionRun.id == run_id,
                        ExecutionRun.status.in_(TERMINAL_STATUSES),
                        ExecutionRun.completed_at.is_not(None),
                        ExecutionRun.completed_at <= cutoff,
                        ExecutionRun.checkpoint_deleted_at.is_(None),
                        _lease_released(),
                        Task.status.in_(TERMINAL_STATUSES),
                    )
                    .with_for_update(of=ExecutionRun, skip_locked=True)
                )
            ).first()
            await session.rollback()
            if row is None or not row.thread_id:
                return None
            return str(row.thread_id)


__all__ = [
    "CHECKPOINT_RETENTION_DAYS",
    "CheckpointRetentionService",
    "EVENT_RETENTION_DAYS",
    "EventRetentionService",
    "RetentionStats",
    "TOOL_LOG_RETENTION_DAYS",
    "ToolLogRetentionService",
]
