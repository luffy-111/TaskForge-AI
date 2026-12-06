"""任务业务逻辑：创建、查询、取消（不启动 Agent）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admission import (
    acquire_global_task_admission_lock,
    acquire_user_admission_row_lock,
    begin_task_admission_budget,
)
from app.core.config import Settings
from app.core.exceptions import (
    GlobalPendingLimitError,
    IdempotencyConflictError,
    InvalidStateError,
    InvalidTokenError,
    NotFoundError,
    TaskConcurrencyLimitError,
    TaskDeletedError,
    UserPendingLimitError,
    ValidationAppError,
)
from app.core.idempotency import build_request_fingerprint
from app.models.approval import Approval
from app.models.task import Task
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.models.user import User
from app.repositories.conversation import ConversationRepository
from app.repositories.execution_run import ExecutionRunRepository
from app.repositories.task import TaskRepository
from app.repositories.task_event import TaskEventRepository
from app.schemas.task import TaskCreate
from app.services.message import MessageService

MAX_EXECUTING_TASKS = 3
DEFAULT_MAX_USER_PENDING = 10
DEFAULT_MAX_GLOBAL_PENDING = 100
DEFAULT_ADMISSION_LOCK_TIMEOUT_SECONDS = 2.0
DEFAULT_ADMISSION_TRANSACTION_TIMEOUT_SECONDS = 8.0
DEFAULT_DATABASE_STATEMENT_TIMEOUT_SECONDS = 5.0
DEFAULT_DATABASE_LOCK_TIMEOUT_SECONDS = 2.0
VALID_STATUSES = {
    "pending",
    "running",
    "waiting_approval",
    "completed",
    "failed",
    "cancelled",
}


class TaskService:
    def __init__(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        settings: Settings | None = None,
    ) -> None:
        self.session = session
        self.user_id = user_id
        # The API always passes the application Settings. Tests and legacy
        # callers keep the historical default when no Settings is supplied.
        self.max_executing_tasks = (
            settings.max_user_concurrent if settings is not None else MAX_EXECUTING_TASKS
        )
        self.max_user_pending = (
            settings.max_user_pending_tasks if settings is not None else DEFAULT_MAX_USER_PENDING
        )
        self.max_global_pending = (
            settings.max_global_pending_tasks
            if settings is not None
            else DEFAULT_MAX_GLOBAL_PENDING
        )
        self.admission_lock_timeout = (
            settings.task_admission_lock_timeout_seconds
            if settings is not None
            else DEFAULT_ADMISSION_LOCK_TIMEOUT_SECONDS
        )
        self.admission_transaction_timeout = (
            settings.task_admission_transaction_timeout_seconds
            if settings is not None
            else DEFAULT_ADMISSION_TRANSACTION_TIMEOUT_SECONDS
        )
        self.database_statement_timeout = (
            settings.database_statement_timeout_seconds
            if settings is not None
            else DEFAULT_DATABASE_STATEMENT_TIMEOUT_SECONDS
        )
        self.database_lock_timeout = (
            settings.database_lock_timeout_seconds
            if settings is not None
            else DEFAULT_DATABASE_LOCK_TIMEOUT_SECONDS
        )
        self.tasks = TaskRepository(session, user_id)
        self.conversations = ConversationRepository(session, user_id)
        self.runs = ExecutionRunRepository(session, user_id)
        self.events = TaskEventRepository(session)
        self.messages = MessageService(session, user_id)
        self.last_cancelled_run_id: uuid.UUID | None = None

    @staticmethod
    def _replay_existing(existing: Task, fingerprint: str) -> tuple[Task, bool]:
        if existing.idempotency_fingerprint != fingerprint:
            raise IdempotencyConflictError()
        if existing.deleted_at is not None:
            raise TaskDeletedError()
        return existing, False

    async def create(self, payload: TaskCreate, idempotency_key: str | None) -> tuple[Task, bool]:
        config: dict[str, object] = dict(payload.config or {})
        if payload.attachment_ids:
            # 附件实体表在后续批次落地；此处仅保留请求中的引用，避免信息丢失。
            config["attachment_ids"] = [
                str(attachment_id) for attachment_id in payload.attachment_ids
            ]

        # 幂等指纹覆盖最终请求语义；config 键顺序不影响结果。
        fingerprint = build_request_fingerprint(
            objective=payload.objective,
            conversation_id=payload.conversation_id,
            config=config,
        )

        # 合法幂等重放优先于任何业务容量判断：已创建的 Task 不占新容量，
        # 也不得因当前执行中/Pending 已满而被 429 拒绝。
        if idempotency_key:
            existing = await self.tasks.get_by_idempotency_key(self.user_id, idempotency_key)
            if existing is not None:
                return self._replay_existing(existing, fingerprint)

        if payload.conversation_id is not None:
            conversation = await self.conversations.get_by_id(payload.conversation_id)
            if conversation is None:
                raise NotFoundError("Conversation not found")

        # 全局准入锁串行化“容量检查 + 写入”；不同用户持有不同 User 行锁
        # 并不能保护同一全局容量。锁只覆盖本短事务，不调用 Redis/Qwen。
        admission_budget = await begin_task_admission_budget(
            self.session,
            total_seconds=self.admission_transaction_timeout,
            default_lock_timeout_seconds=self.database_lock_timeout,
            statement_timeout_seconds=self.database_statement_timeout,
        )
        await acquire_global_task_admission_lock(
            self.session, timeout_seconds=self.admission_lock_timeout
        )

        # 与 Dispatcher 的 claim_pending_candidate 共用同一用户行锁，避免
        # “先 COUNT 再写入”被并发请求绕过；同样使用有界等待。
        await admission_budget.apply_lock_wait(
            self.session, lock_timeout_seconds=self.admission_lock_timeout
        )
        if not await acquire_user_admission_row_lock(
            self.session, self.user_id, timeout_seconds=self.admission_lock_timeout
        ):
            raise NotFoundError("User not found")
        # Authentication happened before this transaction. Re-check the account
        # status under the same user row lock so a disable racing the request
        # cannot create new work.
        admission_user = (
            await self.session.execute(
                select(User.status, User.deleted_at).where(User.id == self.user_id)
            )
        ).first()
        if admission_user is None or admission_user.deleted_at is not None:
            raise NotFoundError("User not found")
        if admission_user.status == "disabled":
            raise InvalidTokenError()
        # 锁已获取。后续 COUNT、INSERT、FK 与 Message 写入仍共享同一整体
        # 业务预算，且 lock_timeout 恢复到普通数据库默认值而不是 0。
        await admission_budget.apply(self.session)

        # Serialize against Conversation soft deletion (User -> Conversation ->
        # Task). The earlier read is only a fast 404; this locked re-read is the
        # authoritative deleted_at check.
        if payload.conversation_id is not None:
            conversation = await self.conversations.get_by_id_for_share(payload.conversation_id)
            if conversation is None:
                raise NotFoundError("Conversation not found")

        # 等待全局准入锁期间，相同幂等键可能已被其他事务创建并提交。
        if idempotency_key:
            existing = await self.tasks.get_by_idempotency_key(self.user_id, idempotency_key)
            if existing is not None:
                return self._replay_existing(existing, fingerprint)

        await admission_budget.apply(self.session)
        if await self.tasks.count_executing(self.user_id) >= self.max_executing_tasks:
            raise TaskConcurrencyLimitError()
        if await self.tasks.count_pending(self.user_id) >= self.max_user_pending:
            raise UserPendingLimitError()
        if await self.tasks.count_global_pending() >= self.max_global_pending:
            raise GlobalPendingLimitError()

        await admission_budget.apply(self.session)
        if idempotency_key:
            task, created = await self.tasks.create_idempotent(
                user_id=self.user_id,
                objective=payload.objective,
                conversation_id=payload.conversation_id,
                config=config or None,
                idempotency_key=idempotency_key,
                idempotency_fingerprint=fingerprint,
            )
            if not created:
                return self._replay_existing(task, fingerprint)
        else:
            task = await self.tasks.create(
                user_id=self.user_id,
                objective=payload.objective,
                conversation_id=payload.conversation_id,
                config=config or None,
            )
            created = True

        # Task → 首个 Run：同一事务；提交由调用方负责。
        await admission_budget.apply(self.session)
        await self.runs.create_initial(task_id=task.id)

        # USER Message 与 Task/Run 同事务；数据库唯一索引保证一个 Task 只有一条。
        if payload.conversation_id is not None:
            await admission_budget.apply(self.session)
            await self.messages.create_message(
                conversation_id=payload.conversation_id,
                role="user",
                content=payload.objective,
                content_type="text",
                metadata={"task_id": str(task.id), "source": "task_creation"},
                task_id=task.id,
            )

        return task, created

    async def list_page(
        self, *, status: str | None, page: int, page_size: int
    ) -> tuple[list[Task], int]:
        if status is not None and status not in VALID_STATUSES:
            raise ValidationAppError(f"Invalid status: {status}")
        return await self.tasks.list_page(status=status, page=page, page_size=page_size)

    async def get(self, task_id: uuid.UUID) -> Task:
        task = await self.tasks.get_by_id(task_id)
        if task is None:
            raise NotFoundError("Task not found")
        return task

    async def delete(self, task_id: uuid.UUID) -> None:
        """Soft-delete a terminal owned Task; never cancels or rewrites evidence."""
        terminal = {"completed", "failed", "cancelled"}
        task = await self.tasks.get_by_id_for_update(task_id)
        if task is None:
            existing = await self.tasks.get_by_id_any(task_id)
            if existing is not None and existing.deleted_at is not None:
                return  # idempotent repeat
            raise NotFoundError("Task not found")
        if task.status not in terminal:
            raise InvalidStateError("Active task cannot be deleted")
        now = datetime.now(UTC)
        task.deleted_at = now
        task.updated_at = now
        # The committed terminal state, runs, events, tool evidence and
        # checkpoints remain untouched.
        task.version += 1
        await self.session.flush()

    async def cancel(self, task_id: uuid.UUID, *, cancel_reason: str = "user_cancelled") -> Task:
        cancelled = await self.tasks.cancel_if_cancellable(task_id)
        if cancelled is None:
            # 未更新成功：区分不存在与状态不允许
            existing = await self.tasks.get_by_id(task_id)
            if existing is None:
                raise NotFoundError("Task not found")
            raise InvalidStateError("Task cannot be cancelled in its current state")

        run = await self.runs.cancel_active_for_task(task_id)
        if run is None:
            return cancelled
        self.last_cancelled_run_id = run.id

        db_now = (await self.session.execute(select(func.clock_timestamp()))).scalar_one()
        calls = list(
            (
                await self.session.execute(
                    select(ToolCallModel)
                    .where(
                        ToolCallModel.run_id == run.id,
                        ToolCallModel.status.in_(("pending", "running")),
                    )
                    .order_by(ToolCallModel.created_at.asc(), ToolCallModel.id.asc())
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )
        approvals = list(
            (
                await self.session.execute(
                    select(Approval)
                    .where(
                        Approval.run_id == run.id,
                        Approval.status == "pending",
                    )
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )
        for approval in approvals:
            approval.status = "rejected"
            approval.decision_reason = (
                "task cancelled" if cancel_reason == "user_cancelled" else cancel_reason
            )
            approval.decided_at = db_now
            approval.version += 1
            approval.updated_at = db_now
            await self.events.append_run_event(
                run_id=run.id,
                event_type="approval_rejected",
                event_source="system",
                event_data={
                    "approval_id": str(approval.id),
                    "tool_call_id": (str(approval.tool_call_id) if approval.tool_call_id else None),
                    "status": "rejected",
                    "reason": (
                        "task cancelled" if cancel_reason == "user_cancelled" else cancel_reason
                    ),
                },
                allow_terminal=True,
            )

        for call in calls:
            latest = (
                await self.session.execute(
                    select(ToolResultModel)
                    .where(ToolResultModel.tool_call_id == call.id)
                    .order_by(ToolResultModel.attempt_number.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            attempt = (latest.attempt_number + 1) if latest is not None else 1
            was_running = call.status == "running"
            result = ToolResultModel(
                tool_call_id=call.id,
                attempt_number=attempt,
                outcome="uncertain" if was_running else "failed",
                output_data=None,
                error_type=(
                    "task_cancelled" if cancel_reason == "user_cancelled" else cancel_reason
                ),
                error_message=(
                    "执行被取消，运行中的工具结果未知" if was_running else "任务在工具开始前被取消"
                ),
                execution_time_ms=None,
                raw_response=None,
            )
            self.session.add(result)
            call.status = "uncertain" if was_running else "failed"
            call.completed_at = db_now
            call.updated_at = db_now
            await self.events.append_run_event(
                run_id=run.id,
                event_type=("tool_call_uncertain" if was_running else "tool_call_failed"),
                event_source="system",
                event_data={
                    "tool_name": call.tool_name,
                    "logical_call_id": call.logical_call_id,
                    "attempt_number": attempt,
                    "error_type": (
                        "task_cancelled" if cancel_reason == "user_cancelled" else cancel_reason
                    ),
                    "uncertain": was_running,
                },
                allow_terminal=True,
            )
        await self.session.flush()

        # 用户侧取消事件在 Run 刚进入终态的同一事务中追加；
        # 执行侧写入仍必须带 fence 且不得写终态 Run。
        await self.events.append_run_event(
            run_id=run.id,
            event_type="run_cancelled",
            event_source="system",
            event_data={"reason": cancel_reason},
            allow_terminal=True,
        )
        return cancelled
