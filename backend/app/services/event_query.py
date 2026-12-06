"""Run 事件的持久化查询与公开投影编排（Batch 04-B）。

PostgreSQL 是唯一可靠事件来源。每次调用都使用独立、短生命周期的
``AsyncSession``；查询结束立即释放连接并提交快照，绝不把事务持有到向
客户端发送事件或等待下一轮轮询期间。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import NotFoundError
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall
from app.models.tool_result import ToolResult
from app.models.user import User
from app.repositories.execution_run import TERMINAL_RUN_STATUSES
from app.services.public_event import (
    EventEnrichment,
    EventRow,
    PublicEvent,
    is_known_public_event,
    is_terminal_db_event,
    project_event,
)
from app.services.public_view import public_tool_output


@dataclass(frozen=True)
class StreamAccess:
    """一次归属/状态快照；同时用于初始鉴权与周期性撤销检查。"""

    task_id: uuid.UUID
    status: str
    last_event_sequence: int
    token_version: int
    user_status: str
    locked_until: datetime | None
    event_history_floor: int = 0


@dataclass(frozen=True)
class InvalidPublicEvent:
    """已批准公开但载荷损坏的事件；必须显式通知，不能静默跳过。"""

    sequence_number: int
    event_type: str
    terminal: bool


StreamItem = PublicEvent | InvalidPublicEvent


@dataclass(frozen=True)
class EventBatch:
    """有界批次结果；``scanned_through`` 必定越过内部事件。"""

    items: list[StreamItem]
    scanned_through: int
    terminal_emitted: bool

    @property
    def events(self) -> list[PublicEvent]:
        return [item for item in self.items if isinstance(item, PublicEvent)]


@dataclass(frozen=True)
class PollResult:
    """一次轮询：事件批次；仅当本批为空时才附带归属/终态快照。"""

    batch: EventBatch
    access: StreamAccess | None


class RunEventQueryService:
    """只读服务：不修改状态、不获取/续约租约、不触发 Agent 执行。"""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self._session_factory = session_factory

    async def get_access(self, *, run_id: uuid.UUID, user_id: uuid.UUID) -> StreamAccess:
        """初始鉴权：资源不存在、软删除或不属于该用户时统一 404。"""
        access = await self.check_access(run_id=run_id, user_id=user_id)
        if access is None:
            raise NotFoundError("Execution run not found")
        return access

    async def check_access(self, *, run_id: uuid.UUID, user_id: uuid.UUID) -> StreamAccess | None:
        async with self._session_factory() as session:
            return await self._read_access(session, run_id=run_id, user_id=user_id)

    @staticmethod
    async def _read_access(
        session: AsyncSession, *, run_id: uuid.UUID, user_id: uuid.UUID
    ) -> StreamAccess | None:
        row = (
            await session.execute(
                select(
                    ExecutionRun.task_id.label("task_id"),
                    ExecutionRun.status.label("run_status"),
                    ExecutionRun.last_event_sequence.label("last_event_sequence"),
                    ExecutionRun.event_history_floor.label("event_history_floor"),
                    User.token_version.label("token_version"),
                    User.status.label("user_status"),
                    User.locked_until.label("locked_until"),
                )
                .select_from(ExecutionRun)
                .join(Task, Task.id == ExecutionRun.task_id)
                .join(User, User.id == Task.user_id)
                .where(
                    ExecutionRun.id == run_id,
                    Task.user_id == user_id,
                    Task.deleted_at.is_(None),
                    User.deleted_at.is_(None),
                )
            )
        ).first()
        if row is None:
            return None
        return StreamAccess(
            task_id=cast(uuid.UUID, row.task_id),
            status=cast(str, row.run_status),
            last_event_sequence=int(row.last_event_sequence),
            event_history_floor=int(row.event_history_floor),
            token_version=int(row.token_version),
            user_status=cast(str, row.user_status),
            locked_until=cast(datetime | None, row.locked_until),
        )

    async def poll(
        self,
        *,
        run_id: uuid.UUID,
        user_id: uuid.UUID,
        after_sequence: int,
        limit: int,
    ) -> PollResult:
        """一个短会话内完成“取事件；若为空再取状态”，避免事务跨发送持有。

        状态读取必须发生在事件查询之后：若状态已经是终态，则同一终态事务提交
        的终态事件在随后任何快照中必然可见，不会因提前关闭而丢失。
        """
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(
                        TaskEvent.sequence_number,
                        TaskEvent.event_type,
                        TaskEvent.event_data,
                        TaskEvent.task_id,
                        TaskEvent.run_id,
                        TaskEvent.created_at,
                    )
                    .join(Task, Task.id == TaskEvent.task_id)
                    .where(
                        TaskEvent.run_id == run_id,
                        Task.user_id == user_id,
                        Task.deleted_at.is_(None),
                        TaskEvent.sequence_number > after_sequence,
                    )
                    .order_by(TaskEvent.sequence_number.asc())
                    .limit(limit)
                )
            ).all()
            if not rows:
                access = await self._read_access(session, run_id=run_id, user_id=user_id)
                return PollResult(
                    batch=EventBatch(
                        items=[], scanned_through=after_sequence, terminal_emitted=False
                    ),
                    access=access,
                )

            event_rows = [
                EventRow(
                    sequence_number=int(row.sequence_number),
                    event_type=cast(str, row.event_type),
                    event_data=cast(dict[str, object] | None, row.event_data),
                    task_id=cast(uuid.UUID, row.task_id),
                    run_id=cast(uuid.UUID, row.run_id),
                    created_at=cast(datetime, row.created_at),
                )
                for row in rows
            ]
            enrichment = await self._enrich(session, run_id=run_id, rows=event_rows)

        scanned_through = event_rows[-1].sequence_number
        items: list[StreamItem] = []
        for row in event_rows:
            projected = project_event(row, enrichment)
            if projected is not None:
                items.append(projected)
            elif is_known_public_event(row.event_type):
                # 已批准公开但载荷损坏：显式通知，绝不静默当作内部事件。
                items.append(
                    InvalidPublicEvent(
                        sequence_number=row.sequence_number,
                        event_type=row.event_type,
                        terminal=is_terminal_db_event(row.event_type),
                    )
                )
            # 未知/内部事件：安全过滤，扫描位置继续前进。
        return PollResult(
            batch=EventBatch(
                items=items,
                scanned_through=scanned_through,
                terminal_emitted=any(
                    isinstance(item, PublicEvent) and item.terminal for item in items
                ),
            ),
            access=None,
        )

    async def fetch_batch(
        self,
        *,
        run_id: uuid.UUID,
        user_id: uuid.UUID,
        after_sequence: int,
        limit: int,
    ) -> EventBatch:
        result = await self.poll(
            run_id=run_id, user_id=user_id, after_sequence=after_sequence, limit=limit
        )
        return result.batch

    # ------------------------------------------------------------------ helpers
    async def _enrich(
        self,
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        rows: list[EventRow],
    ) -> EventEnrichment:
        step_ids: set[uuid.UUID] = set()
        logical_attempts: set[tuple[str, int]] = set()
        for row in rows:
            data = row.event_data if isinstance(row.event_data, dict) else {}
            if row.event_type in {"step_started", "step_completed", "step_failed"}:
                step_id = _parse_uuid(data.get("step_id"))
                if step_id is not None:
                    step_ids.add(step_id)
            elif row.event_type == "tool_call_completed":
                logical_id = data.get("logical_call_id")
                attempt = data.get("attempt_number")
                if isinstance(logical_id, str) and isinstance(attempt, int):
                    logical_attempts.add((logical_id, attempt))

        step_names = await self._load_step_names(session, run_id=run_id, step_ids=step_ids)
        tool_results = await self._load_tool_results(
            session, run_id=run_id, logical_attempts=logical_attempts
        )
        return EventEnrichment(step_names=step_names, tool_results=tool_results)

    @staticmethod
    async def _load_step_names(
        session: AsyncSession, *, run_id: uuid.UUID, step_ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        if not step_ids:
            return {}
        rows = (
            await session.execute(
                select(ExecutionStep.id, ExecutionStep.name).where(
                    ExecutionStep.run_id == run_id,
                    ExecutionStep.id.in_(step_ids),
                )
            )
        ).all()
        return {cast(uuid.UUID, row.id): cast(str, row.name) for row in rows}

    @staticmethod
    async def _load_tool_results(
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        logical_attempts: set[tuple[str, int]],
    ) -> dict[tuple[str, int], dict[str, object]]:
        """一次批量查询调用与结果，避免逐事件 N+1。"""
        if not logical_attempts:
            return {}
        logical_ids = {logical for logical, _ in logical_attempts}
        call_rows = (
            await session.execute(
                select(ToolCall.id, ToolCall.logical_call_id, ToolCall.tool_name).where(
                    ToolCall.run_id == run_id,
                    ToolCall.logical_call_id.in_(logical_ids),
                )
            )
        ).all()
        if not call_rows:
            return {}
        logical_by_call: dict[uuid.UUID, str] = {
            cast(uuid.UUID, row.id): cast(str, row.logical_call_id) for row in call_rows
        }
        tool_name_by_call: dict[uuid.UUID, str] = {
            cast(uuid.UUID, row.id): cast(str, row.tool_name) for row in call_rows
        }
        result_rows = (
            await session.execute(
                select(
                    ToolResult.tool_call_id,
                    ToolResult.attempt_number,
                    ToolResult.outcome,
                    ToolResult.output_data,
                ).where(ToolResult.tool_call_id.in_(list(logical_by_call)))
            )
        ).all()
        results: dict[tuple[str, int], dict[str, object]] = {}
        for row in result_rows:
            call_id = cast(uuid.UUID, row.tool_call_id)
            logical_id = logical_by_call.get(call_id)
            if logical_id is None or row.outcome != "succeeded":
                continue
            key = (logical_id, int(row.attempt_number))
            if key not in logical_attempts:
                continue
            sanitized = public_tool_output(
                tool_name_by_call[call_id], cast(object, row.output_data)
            )
            if sanitized:
                results[key] = sanitized
        return results


def _parse_uuid(value: object) -> uuid.UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


__all__ = [
    "EventBatch",
    "InvalidPublicEvent",
    "PollResult",
    "RunEventQueryService",
    "StreamAccess",
    "StreamItem",
    "TERMINAL_RUN_STATUSES",
]
