"""带审计、幂等与 fencing 的工具执行服务。

事务边界刻意分成两个短事务：

1. 调用开始事务：锁定 execution_runs 行，校验 owner/generation/状态/租约，
   创建或认领 tool_calls 记录，写入开始事件，然后提交。
2. 结果持久化事务：重新锁定并校验 fence，写入 tool_results 尝试记录、更新
   tool_calls 终态并追加事件，然后提交。

工具执行发生在两个事务之间，绝不在持有数据库事务时等待工具。工具超时归类为
uncertain，而不是 failed；结果未知时不得自动按普通失败重试。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import InvalidStateError, LeaseConflictError, NotFoundError
from app.core.execution_errors import DeadlineExceededError
from app.core.idempotency import build_tool_idempotency_key, build_tool_request_hash
from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.task import Task
from app.models.tool_call import ToolCall as ToolCallModel
from app.models.tool_result import ToolResult as ToolResultModel
from app.providers.schemas import ToolCall as ProviderToolCall
from app.providers.schemas import ToolResponse as ProviderToolResponse
from app.providers.schemas import tool_result_content
from app.repositories.execution_run import LeaseFence
from app.repositories.task_event import TaskEventRepository
from app.services.execution_authorization import lock_active_user_for_execution
from app.tools.exceptions import (
    ToolApprovalRequired,
    ToolBudgetExceeded,
    ToolConcurrentExecution,
    ToolIdempotencyConflict,
    ToolPolicyViolation,
    ToolValidationError,
)
from app.tools.registry import ToolRegistry
from app.tools.schemas import ToolContext, ToolDefinition, ToolOutcome, ToolResult

EXECUTABLE_RUN_STATUSES = ("running", "waiting_approval")
TERMINAL_CALL_STATUSES = ("completed", "failed", "timeout", "uncertain")

# 仅用于同一进程内对“已开始但尚未执行”的快照做重入保护。跨进程安全仍由
# 数据库状态、租约 generation 与 retry_count 保证；该集合不构成全局并发控制。
_IN_FLIGHT_STARTED_CALLS: set[tuple[uuid.UUID, uuid.UUID]] = set()
MAX_OUTPUT_BYTES = 1_048_576 - 4096  # 为 outcome/error 包装与 JSON 分隔符预留空间
MAX_ERROR_CHARS = 4096


@dataclass(frozen=True)
class ToolExecutionPolicy:
    """服务端执行策略；模型输出无法修改这些值。"""

    allowed_risk_levels: frozenset[str] = frozenset({"low", "medium"})
    approval_supported: bool = False
    allow_external_side_effects: bool = False


@dataclass(frozen=True)
class ToolExecutionContext:
    """执行坐标。包含归属信息，不包含租约或密钥。"""

    task_id: uuid.UUID
    run_id: uuid.UUID
    user_id: uuid.UUID
    step_logical_id: str
    step_id: uuid.UUID | None = None
    llm_call_index: int = 1
    plan_version: int = 1
    deadline_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.step_logical_id or len(self.step_logical_id) > 100:
            raise ValueError("step_logical_id 必须为 1-100 个字符")
        if self.llm_call_index < 1:
            raise ValueError("llm_call_index 必须 >= 1")
        if self.plan_version < 1:
            raise ValueError("plan_version 必须 >= 1")


@dataclass(frozen=True)
class ToolCallLimits:
    """Persistent tool-call budget checked in the same transaction as insertion."""

    max_tool_calls: int | None = None
    max_tool_calls_per_step: int | None = None


class ToolExecutionResponse(BaseModel):
    """统一的工具执行结果，可直接转换为 Provider 的 tool 消息。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool_call_id: uuid.UUID
    # 计划驱动的调用没有平台协议 ID；绝不伪造。
    provider_tool_call_id: str | None
    logical_call_id: str
    tool_name: str
    attempt_number: int = Field(ge=1)
    outcome: ToolOutcome
    data: dict[str, Any] | None = None
    error_type: str | None = None
    error_message: str | None = None
    execution_time_ms: int | None = Field(default=None, ge=0)
    reused: bool = False

    def to_provider_response(self) -> ProviderToolResponse:
        if self.provider_tool_call_id is None:
            raise InvalidStateError("计划驱动调用没有平台 tool_call_id，不能转换为 Provider 消息")
        return ProviderToolResponse(
            tool_call_id=self.provider_tool_call_id,
            name=self.tool_name,
            content=tool_result_content(
                outcome=self.outcome,
                data=self.data,
                error_type=self.error_type,
                error_message=self.error_message,
            ),
            is_error=self.outcome != "succeeded",
        )


class PlannedToolCall(BaseModel):
    """计划驱动的工具请求；没有平台协议 ID，也不得伪造。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    logical_call_id: str = Field(min_length=1, max_length=100)
    tool_name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,99}$")
    arguments: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class ToolCallRequest:
    """Provider 路径与计划路径在服务内部统一后的请求。

    Provider 路径必须携带平台 ``model_tool_call_id``；计划路径必须为 ``None``。
    """

    tool_name: str
    arguments: dict[str, Any]
    logical_call_id: str | None
    model_tool_call_id: str | None

    def __post_init__(self) -> None:
        if self.model_tool_call_id is None and self.logical_call_id is None:
            raise ValueError("工具调用必须提供平台 ID 或计划逻辑 ID")


@dataclass(frozen=True)
class PreparedToolCall:
    """已提交到数据库、可以安全执行的逻辑调用。"""

    tool_call_id: uuid.UUID
    provider_tool_call_id: str | None
    logical_call_id: str
    tool_name: str
    parameters: dict[str, Any]
    request_hash: str
    idempotency_key: str
    attempt_number: int
    timeout_seconds: int
    max_retries: int
    claim_retry_count: int
    requires_approval: bool = False
    validated_params: BaseModel | None = None
    terminal: ToolExecutionResponse | None = None
    # prepared: pending 记录已提交但尚未开始；started: 已写 started 事件；
    # terminal: 已有终态结果，调用方只能复用。
    phase: str = "started"


@dataclass(frozen=True)
class _ResolvedRequest:
    logical_id: str
    tool_name: str
    params: dict[str, Any]
    definition: ToolDefinition | None
    validated: BaseModel | None
    request_hash: str
    idempotency_key: str
    rejection_type: str | None = None
    rejection_message: str | None = None


def _truncate_error(message: str | None) -> str | None:
    if message is None:
        return None
    return message[:MAX_ERROR_CHARS]


def _bounded_output(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if data is None:
        return None
    try:
        encoded = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
    except (TypeError, ValueError):
        return {"truncated": True, "reason": "unserializable_output"}
    if len(encoded) <= MAX_OUTPUT_BYTES:
        return data
    return {"truncated": True, "original_bytes": len(encoded)}


class ToolExecutionService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        registry: ToolRegistry,
        policy: ToolExecutionPolicy | None = None,
        event_source: str = "agent",
    ) -> None:
        self._session_factory = session_factory
        self._registry = registry
        self._policy = policy or ToolExecutionPolicy()
        self._event_source = event_source

    # ------------------------------------------------------------------ 公共入口
    async def execute(
        self,
        call: ProviderToolCall,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
        call_index: int = 0,
        logical_call_id: str | None = None,
        retry_failed: bool = False,
    ) -> ToolExecutionResponse:
        """完成一次完整工具调用：开始记录 → 执行 → 结果持久化。"""
        prepared = await self.begin_call(
            call,
            context=context,
            fence=fence,
            call_index=call_index,
            logical_call_id=logical_call_id,
            retry_failed=retry_failed,
        )
        if prepared.terminal is not None:
            return prepared.terminal
        return await self._execute_prepared_tool(prepared, context=context, fence=fence)

    async def begin_call(
        self,
        call: ProviderToolCall,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
        call_index: int = 0,
        logical_call_id: str | None = None,
        retry_failed: bool = False,
    ) -> PreparedToolCall:
        """Provider 路径：校验工具与参数，创建并开始逻辑调用（保留既有语义）。

        该路径由模型真实 Tool Calling 响应驱动，平台 ``tool_call_id`` 必须存在。
        """
        logical_id = logical_call_id or self._derive_logical_call_id(context, call, call_index)
        if len(logical_id) > 100:
            raise ValueError("logical_call_id 不能超过 100 个字符")
        resolved = self._resolve_request(
            ToolCallRequest(
                tool_name=call.name,
                arguments=dict(call.arguments),
                logical_call_id=logical_id,
                model_tool_call_id=call.id,
            ),
            context=context,
        )
        if resolved.rejection_type is not None:
            return await self._record_rejection(
                model_tool_call_id=call.id,
                tool_name=resolved.tool_name,
                context=context,
                fence=fence,
                logical_id=resolved.logical_id,
                params=resolved.params,
                request_hash=resolved.request_hash,
                idem_key=resolved.idempotency_key,
                definition=resolved.definition,
                error_type=resolved.rejection_type,
                error_message=resolved.rejection_message or "工具调用被拒绝",
            )
        if resolved.definition is None or resolved.validated is None:
            raise InvalidStateError("工具定义或参数未完成校验")

        definition = resolved.definition
        validated = resolved.validated
        for _ in range(2):
            try:
                async with self._session_factory() as session:
                    run = await self._lock_run(session, context, fence)
                    await self._check_step(session, context)
                    existing = await self._find_existing(
                        session,
                        run_id=context.run_id,
                        logical_call_id=resolved.logical_id,
                        idempotency_key=resolved.idempotency_key,
                    )
                    if existing is not None:
                        prepared = await self._prepare_existing(
                            session,
                            run=run,
                            existing=existing,
                            definition=definition,
                            model_tool_call_id=call.id,
                            context=context,
                            fence=fence,
                            params=resolved.params,
                            validated=validated,
                            request_hash=resolved.request_hash,
                            idem_key=resolved.idempotency_key,
                            retry_failed=retry_failed,
                        )
                        await session.commit()
                        return prepared

                    db_now = await self._db_now(session)
                    model = await self._insert_call(
                        session,
                        model_tool_call_id=call.id,
                        context=context,
                        fence=fence,
                        logical_id=resolved.logical_id,
                        tool_name=definition.name,
                        params=resolved.params,
                        request_hash=resolved.request_hash,
                        idem_key=resolved.idempotency_key,
                        definition=definition,
                        status="running",
                        started_at=db_now,
                    )
                    await self._append_event(
                        session,
                        run,
                        fence,
                        "tool_call_started",
                        {
                            "tool_name": definition.name,
                            "logical_call_id": resolved.logical_id,
                            "attempt_number": 1,
                            "retry": False,
                        },
                    )
                    await session.commit()
                    return PreparedToolCall(
                        tool_call_id=model.id,
                        provider_tool_call_id=call.id,
                        logical_call_id=resolved.logical_id,
                        tool_name=definition.name,
                        parameters=resolved.params,
                        request_hash=resolved.request_hash,
                        idempotency_key=resolved.idempotency_key,
                        attempt_number=1,
                        timeout_seconds=definition.timeout_seconds,
                        max_retries=definition.max_retries,
                        claim_retry_count=0,
                        requires_approval=definition.requires_approval,
                        validated_params=validated,
                        phase="started",
                    )
            except IntegrityError:
                # 唯一约束竞争：另一个执行者已创建同一逻辑调用，回到循环读取既有记录。
                continue
        raise ToolConcurrentExecution("并发创建工具调用冲突，请稍后重试")

    async def prepare_call(
        self,
        call: PlannedToolCall,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
        limits: ToolCallLimits | None = None,
    ) -> PreparedToolCall:
        """计划路径：创建 pending 记录，但不写 started 事件、不执行工具。

        该调用没有平台 ``tool_call_id``；内部 UUID 由数据库生成，
        ``model_tool_call_id`` 保持 NULL。
        """
        if len(call.logical_call_id) > 100:
            raise ValueError("logical_call_id 不能超过 100 个字符")
        resolved = self._resolve_request(
            ToolCallRequest(
                tool_name=call.tool_name,
                arguments=dict(call.arguments),
                logical_call_id=call.logical_call_id,
                model_tool_call_id=None,
            ),
            context=context,
        )
        if resolved.rejection_type is not None:
            return await self._record_rejection(
                model_tool_call_id=None,
                tool_name=resolved.tool_name,
                context=context,
                fence=fence,
                logical_id=resolved.logical_id,
                params=resolved.params,
                request_hash=resolved.request_hash,
                idem_key=resolved.idempotency_key,
                definition=resolved.definition,
                error_type=resolved.rejection_type,
                error_message=resolved.rejection_message or "工具调用被拒绝",
            )
        if resolved.definition is None or resolved.validated is None:
            raise InvalidStateError("工具定义或参数未完成校验")

        definition = resolved.definition
        validated = resolved.validated
        for _ in range(2):
            try:
                async with self._session_factory() as session:
                    await self._lock_run(session, context, fence)
                    await self._check_step(session, context)
                    existing = await self._find_existing(
                        session,
                        run_id=context.run_id,
                        logical_call_id=resolved.logical_id,
                        idempotency_key=resolved.idempotency_key,
                    )
                    if existing is not None:
                        prepared = await self._prepare_existing_pending(
                            session,
                            existing=existing,
                            definition=definition,
                            context=context,
                            fence=fence,
                            params=resolved.params,
                            validated=validated,
                            request_hash=resolved.request_hash,
                            idem_key=resolved.idempotency_key,
                        )
                        await session.commit()
                        return prepared

                    # 新逻辑调用在同一事务内预占全局/步骤工具预算；重复
                    # prepare 复用既有记录，不重复消耗额度。
                    await self._check_tool_budget(session, context, limits)

                    model = await self._insert_call(
                        session,
                        model_tool_call_id=None,
                        context=context,
                        fence=fence,
                        logical_id=resolved.logical_id,
                        tool_name=definition.name,
                        params=resolved.params,
                        request_hash=resolved.request_hash,
                        idem_key=resolved.idempotency_key,
                        definition=definition,
                        status="pending",
                        started_at=None,
                    )
                    await session.commit()
                    return PreparedToolCall(
                        tool_call_id=model.id,
                        provider_tool_call_id=None,
                        logical_call_id=resolved.logical_id,
                        tool_name=definition.name,
                        parameters=resolved.params,
                        request_hash=resolved.request_hash,
                        idempotency_key=resolved.idempotency_key,
                        attempt_number=1,
                        timeout_seconds=definition.timeout_seconds,
                        max_retries=definition.max_retries,
                        claim_retry_count=0,
                        requires_approval=definition.requires_approval,
                        validated_params=validated,
                        phase="prepared",
                    )
            except IntegrityError:
                continue
        raise ToolConcurrentExecution("并发创建计划工具调用冲突，请稍后重试")

    async def reject_prepared(
        self,
        prepared: PreparedToolCall,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
        reason: str,
        error_type: str = "approval_rejected",
    ) -> ToolExecutionResponse:
        """Record a controlled, never-executed rejection of a pending call.

        Used when an approval is rejected/expires. No started event or external
        side effect is produced; the call becomes a terminal ``failed`` audit
        row so verification cannot mistake it for an unresolved call.
        """
        async with self._session_factory() as session:
            run = await self._lock_run(session, context, fence)
            await self._check_step(session, context)
            call_model = (
                await session.execute(
                    select(ToolCallModel)
                    .where(ToolCallModel.id == prepared.tool_call_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if call_model is None or call_model.run_id != context.run_id:
                raise NotFoundError("Tool call not found for this run")
            if (
                call_model.logical_call_id != prepared.logical_call_id
                or call_model.request_hash != prepared.request_hash
            ):
                raise ToolIdempotencyConflict("工具调用记录与已准备请求不一致")
            latest = await self._latest_result(session, call_model.id)
            if call_model.status in TERMINAL_CALL_STATUSES:
                if latest is None:
                    raise InvalidStateError("终态工具调用缺少结果记录")
                return self._response_from(
                    call_model, latest, reused=True, provider_id=prepared.provider_tool_call_id
                )
            if call_model.status not in ("pending", "running"):
                raise InvalidStateError(f"未知的工具调用状态: {call_model.status}")
            if call_model.status == "running":
                # Running means a side effect may already have occurred. A
                # rejection must not be reported as a definite failure.
                raise InvalidStateError("running tool call cannot be rejected as failed")

            db_now = await self._db_now(session)
            attempt = (latest.attempt_number + 1) if latest is not None else 1
            result_model = await self._insert_result(
                session,
                tool_call_id=call_model.id,
                attempt_number=attempt,
                outcome="failed",
                output_data=None,
                error_type=error_type,
                error_message=reason,
                execution_time_ms=None,
                metadata={},
            )
            call_model.status = "failed"
            call_model.completed_at = db_now
            call_model.updated_at = db_now
            await self._append_event(
                session,
                run,
                fence,
                "tool_call_failed",
                {
                    "tool_name": call_model.tool_name,
                    "logical_call_id": call_model.logical_call_id,
                    "attempt_number": attempt,
                    "error_type": error_type,
                },
            )
            response = self._response_from(
                call_model,
                result_model,
                reused=False,
                provider_id=prepared.provider_tool_call_id,
            )
            await session.commit()
            return response

    async def execute_prepared(
        self,
        prepared: PreparedToolCall,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
    ) -> ToolExecutionResponse:
        """校验 fence/审批后执行已准备的调用；已完成调用只复用结果。"""
        if prepared.terminal is not None:
            return prepared.terminal
        if prepared.phase == "prepared":
            await self._preflight_prepared(prepared, context=context, fence=fence)
            started = await self._start_pending_prepared(prepared, context=context, fence=fence)
            if started.terminal is not None:
                return started.terminal
            prepared = started
        elif prepared.phase != "started":
            raise InvalidStateError(f"未知的工具调用阶段: {prepared.phase}")

        # phase=started 的快照不保证仍由当前执行者拥有、且尚未产生任何结果。
        # 必须先回到数据库确认，否则旧 generation、已完成或超时的调用会被重复
        # 执行（工具副作用无法回滚）。同一进程内的并发重入直接拒绝。
        claim_key = (context.run_id, prepared.tool_call_id)
        if claim_key in _IN_FLIGHT_STARTED_CALLS:
            raise ToolConcurrentExecution("同一逻辑工具调用正在执行中")
        _IN_FLIGHT_STARTED_CALLS.add(claim_key)
        try:
            terminal = await self._confirm_started_prepared(prepared, context=context, fence=fence)
            if terminal is not None:
                return terminal
            return await self._execute_prepared_tool(prepared, context=context, fence=fence)
        finally:
            _IN_FLIGHT_STARTED_CALLS.discard(claim_key)

    async def _confirm_started_prepared(
        self,
        prepared: PreparedToolCall,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
    ) -> ToolExecutionResponse | None:
        """执行 started 尝试前回查数据库。

        返回终态响应表示必须复用、不得执行；返回 ``None`` 表示仍属于当前
        generation 的同一 attempt，可以安全执行一次。超时调用标记为
        uncertain（结果未知），绝不自动重试。
        """
        async with self._session_factory() as session:
            run = await self._lock_run(session, context, fence)
            await self._check_step(session, context)
            call_model = (
                await session.execute(
                    select(ToolCallModel)
                    .where(ToolCallModel.id == prepared.tool_call_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if call_model is None or call_model.run_id != context.run_id:
                raise NotFoundError("Tool call not found for this run")
            if (
                call_model.logical_call_id != prepared.logical_call_id
                or call_model.tool_name != prepared.tool_name
                or call_model.request_hash != prepared.request_hash
            ):
                raise ToolIdempotencyConflict("工具调用记录与已准备请求不一致")
            if context.step_id is not None and call_model.step_id != context.step_id:
                raise NotFoundError("Tool call is not bound to this execution step")
            if call_model.lease_generation != fence.generation:
                raise LeaseConflictError("Tool call belongs to a stale lease generation")
            if call_model.retry_count != prepared.claim_retry_count:
                raise LeaseConflictError("Tool call was re-claimed by a newer attempt")

            latest = await self._latest_result(session, call_model.id)
            if call_model.status in TERMINAL_CALL_STATUSES:
                if latest is None:
                    raise InvalidStateError("终态工具调用缺少结果记录")
                snapshot = self._terminal_prepared(
                    call_model, latest, provider_id=call_model.model_tool_call_id
                )
                await session.rollback()
                return snapshot.terminal
            if call_model.status != "running":
                raise InvalidStateError(f"未知的工具调用状态: {call_model.status}")

            db_now = await self._db_now(session)
            started_at = call_model.started_at
            if started_at is None:
                raise InvalidStateError("运行中的工具调用缺少开始时间")
            if started_at + timedelta(seconds=call_model.timeout_seconds) > db_now:
                await session.rollback()
                return None

            attempt = (latest.attempt_number + 1) if latest is not None else 1
            stale_result = await self._insert_result(
                session,
                tool_call_id=call_model.id,
                attempt_number=attempt,
                outcome="uncertain",
                output_data=None,
                error_type="tool_timeout",
                error_message="上一次尝试超时，结果未知；不得按确定失败自动重试",
                execution_time_ms=None,
                metadata={},
            )
            call_model.status = "uncertain"
            call_model.completed_at = db_now
            call_model.updated_at = db_now
            await self._append_event(
                session,
                run,
                fence,
                "tool_call_uncertain",
                {
                    "tool_name": call_model.tool_name,
                    "logical_call_id": call_model.logical_call_id,
                    "attempt_number": attempt,
                    "error_type": stale_result.error_type,
                },
            )
            snapshot = self._terminal_prepared(
                call_model, stale_result, provider_id=call_model.model_tool_call_id
            )
            await session.commit()
            return snapshot.terminal

    async def _preflight_prepared(
        self,
        prepared: PreparedToolCall,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
    ) -> None:
        """审批与策略校验必须在写 started 事件之前完成。"""
        tool = self._registry.try_get(prepared.tool_name)
        if tool is None:
            raise InvalidStateError("工具在准备之后从注册表消失，拒绝执行")
        definition = tool.definition
        if definition.has_external_side_effects and not self._policy.allow_external_side_effects:
            raise ToolPolicyViolation("本轮不允许执行具有外部副作用的工具")
        if not self._risk_permitted(definition):
            raise ToolPolicyViolation("该工具风险等级不允许自动执行")
        if definition.requires_approval:
            await self._check_approval_requirement(prepared=prepared, context=context, fence=fence)

    def _risk_permitted(self, definition: ToolDefinition) -> bool:
        if definition.risk_level in self._policy.allowed_risk_levels:
            return True
        # A high/critical tool may only pass the policy gate when it is gated by
        # an explicit, per-call approval that is verified later.
        return bool(definition.requires_approval and self._policy.approval_supported)

    def _resolve_request(
        self,
        request: ToolCallRequest,
        *,
        context: ToolExecutionContext,
    ) -> _ResolvedRequest:
        logical_id = request.logical_call_id
        if logical_id is None:
            raise ValueError("内部工具请求缺少逻辑调用 ID")
        tool_name = request.tool_name
        params = dict(request.arguments)
        tool = self._registry.try_get(tool_name)
        if tool is None:
            return _ResolvedRequest(
                logical_id=logical_id,
                tool_name=tool_name,
                params=params,
                definition=None,
                validated=None,
                request_hash=build_tool_request_hash(
                    tool_name=tool_name, tool_version=None, params=params
                ),
                idempotency_key=build_tool_idempotency_key(
                    run_id=context.run_id,
                    step_logical_id=context.step_logical_id,
                    tool_name=tool_name,
                    params=params,
                ),
                rejection_type="tool_not_found",
                rejection_message="模型请求了未注册的工具，已拒绝执行",
            )

        definition = tool.definition
        request_hash = build_tool_request_hash(
            tool_name=definition.name,
            tool_version=definition.version,
            params=params,
        )
        idem_key = build_tool_idempotency_key(
            run_id=context.run_id,
            step_logical_id=context.step_logical_id,
            tool_name=definition.name,
            params=params,
        )
        try:
            validated = tool.validate_params(params)
        except ToolValidationError as exc:
            return _ResolvedRequest(
                logical_id=logical_id,
                tool_name=definition.name,
                params=params,
                definition=definition,
                validated=None,
                request_hash=request_hash,
                idempotency_key=idem_key,
                rejection_type="validation_error",
                rejection_message=str(exc),
            )
        if definition.has_external_side_effects and not self._policy.allow_external_side_effects:
            return _ResolvedRequest(
                logical_id=logical_id,
                tool_name=definition.name,
                params=params,
                definition=definition,
                validated=validated,
                request_hash=request_hash,
                idempotency_key=idem_key,
                rejection_type="external_side_effects_not_permitted",
                rejection_message="本轮不允许执行具有外部副作用的工具",
            )
        if definition.requires_approval and not self._policy.approval_supported:
            return _ResolvedRequest(
                logical_id=logical_id,
                tool_name=definition.name,
                params=params,
                definition=definition,
                validated=validated,
                request_hash=request_hash,
                idempotency_key=idem_key,
                rejection_type="approval_required",
                rejection_message="该工具需要人工审批，本轮没有审批执行链路，已拒绝执行",
            )
        if not self._risk_permitted(definition):
            return _ResolvedRequest(
                logical_id=logical_id,
                tool_name=definition.name,
                params=params,
                definition=definition,
                validated=validated,
                request_hash=request_hash,
                idempotency_key=idem_key,
                rejection_type="risk_level_not_permitted",
                rejection_message="该工具风险等级不允许自动执行",
            )
        return _ResolvedRequest(
            logical_id=logical_id,
            tool_name=definition.name,
            params=params,
            definition=definition,
            validated=validated,
            request_hash=request_hash,
            idempotency_key=idem_key,
        )

    async def _execute_prepared_tool(
        self,
        prepared: PreparedToolCall,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
    ) -> ToolExecutionResponse:
        if prepared.validated_params is None:
            raise InvalidStateError("工具参数未完成校验")
        tool = self._registry.try_get(prepared.tool_name)
        if tool is None:
            raise InvalidStateError("工具在准备之后从注册表消失，拒绝执行")
        definition = tool.definition
        if definition.has_external_side_effects and not self._policy.allow_external_side_effects:
            raise ToolPolicyViolation("本轮不允许执行具有外部副作用的工具")
        if not self._risk_permitted(definition):
            raise ToolPolicyViolation("该工具风险等级不允许自动执行")
        if definition.requires_approval:
            await self._check_approval_requirement(prepared=prepared, context=context, fence=fence)

        tool_context = ToolContext(
            task_id=str(context.task_id),
            run_id=str(context.run_id),
            user_id=str(context.user_id),
            step_logical_id=context.step_logical_id,
            attempt_number=prepared.attempt_number,
        )
        started_at = time.perf_counter()
        try:
            async with asyncio.timeout(prepared.timeout_seconds):
                result = await tool.execute(prepared.validated_params, tool_context)
        except TimeoutError:
            result = ToolResult(
                outcome="uncertain",
                error_type="tool_timeout",
                error_message="工具执行超时，结果未知；不得按确定失败自动重试",
            )
        except asyncio.CancelledError:
            # 取消可能发生在工具已产生副作用之后；尽力记录未知结果，再由恢复对账。
            elapsed_ms = int((time.perf_counter() - started_at) * 1000)
            try:
                await self.complete_call(
                    prepared,
                    ToolResult(
                        outcome="uncertain",
                        error_type="cancelled",
                        error_message="执行被取消，工具结果未知",
                    ),
                    context=context,
                    fence=fence,
                    execution_time_ms=elapsed_ms,
                )
            except Exception:
                pass
            raise
        except Exception as exc:
            result = ToolResult(
                outcome="failed",
                error_type=type(exc).__name__[:100],
                error_message=_truncate_error(str(exc)),
            )

        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        return await self.complete_call(
            prepared,
            result,
            context=context,
            fence=fence,
            execution_time_ms=elapsed_ms,
        )

    async def _start_pending_prepared(
        self,
        prepared: PreparedToolCall,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
    ) -> PreparedToolCall:
        """在独立短事务内重新校验 fence，并把 pending 调用推进到 running。"""
        async with self._session_factory() as session:
            run = await self._lock_run(session, context, fence)
            await self._check_step(session, context)
            call_model = (
                await session.execute(
                    select(ToolCallModel)
                    .where(ToolCallModel.id == prepared.tool_call_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if call_model is None or call_model.run_id != context.run_id:
                raise NotFoundError("Tool call not found for this run")
            if (
                call_model.logical_call_id != prepared.logical_call_id
                or call_model.tool_name != prepared.tool_name
                or call_model.request_hash != prepared.request_hash
            ):
                raise ToolIdempotencyConflict("工具调用记录与已准备请求不一致")
            if context.step_id is not None and call_model.step_id != context.step_id:
                raise NotFoundError("Tool call is not bound to this execution step")

            latest = await self._latest_result(session, call_model.id)
            if call_model.status in TERMINAL_CALL_STATUSES:
                if latest is None:
                    raise InvalidStateError("终态工具调用缺少结果记录")
                terminal = self._terminal_prepared(
                    call_model, latest, provider_id=call_model.model_tool_call_id
                )
                await session.rollback()
                return terminal
            if call_model.status == "running":
                stale_generation = call_model.lease_generation != fence.generation
                db_now = await self._db_now(session)
                started_at = call_model.started_at
                timed_out = (
                    started_at is not None
                    and started_at + timedelta(seconds=call_model.timeout_seconds) <= db_now
                )
                if not stale_generation and not timed_out:
                    raise ToolConcurrentExecution("同一逻辑工具调用正在执行中")
                attempt = (latest.attempt_number + 1) if latest is not None else 1
                stale_result = await self._insert_result(
                    session,
                    tool_call_id=call_model.id,
                    attempt_number=attempt,
                    outcome="uncertain",
                    output_data=None,
                    error_type="tool_timeout" if timed_out else "lease_taken_over",
                    error_message=(
                        "上一次尝试超时，结果未知"
                        if timed_out
                        else "执行租约已被接管，旧执行者结果未知"
                    ),
                    execution_time_ms=None,
                    metadata={},
                )
                call_model.status = "uncertain"
                call_model.completed_at = db_now
                call_model.updated_at = db_now
                await self._append_event(
                    session,
                    run,
                    fence,
                    "tool_call_uncertain",
                    {
                        "tool_name": call_model.tool_name,
                        "logical_call_id": call_model.logical_call_id,
                        "attempt_number": attempt,
                        "error_type": stale_result.error_type,
                    },
                )
                snapshot = self._terminal_prepared(
                    call_model, stale_result, provider_id=call_model.model_tool_call_id
                )
                await session.commit()
                return snapshot
            if call_model.status != "pending":
                raise InvalidStateError(f"未知的工具调用状态: {call_model.status}")

            db_now = await self._db_now(session)
            attempt = (latest.attempt_number + 1) if latest is not None else 1
            call_model.status = "running"
            call_model.lease_generation = fence.generation
            call_model.started_at = db_now
            call_model.completed_at = None
            call_model.updated_at = db_now
            await self._append_event(
                session,
                run,
                fence,
                "tool_call_started",
                {
                    "tool_name": call_model.tool_name,
                    "logical_call_id": call_model.logical_call_id,
                    "attempt_number": attempt,
                    "retry": False,
                },
            )
            started = PreparedToolCall(
                tool_call_id=call_model.id,
                provider_tool_call_id=call_model.model_tool_call_id,
                logical_call_id=call_model.logical_call_id,
                tool_name=call_model.tool_name,
                parameters=dict(call_model.input_params),
                request_hash=call_model.request_hash,
                idempotency_key=call_model.idempotency_key or "",
                attempt_number=attempt,
                timeout_seconds=call_model.timeout_seconds,
                max_retries=call_model.max_retries,
                claim_retry_count=call_model.retry_count,
                requires_approval=call_model.requires_approval,
                validated_params=prepared.validated_params,
                phase="started",
            )
            await session.commit()
            return started

    async def _check_approval_requirement(
        self,
        *,
        prepared: PreparedToolCall,
        context: ToolExecutionContext,
        fence: LeaseFence,
    ) -> None:
        if not self._policy.approval_supported:
            raise ToolApprovalRequired("当前批次没有审批执行链路，拒绝执行需审批工具")
        async with self._session_factory() as session:
            await self._lock_run(session, context, fence)
            approval = (
                await session.execute(
                    select(Approval)
                    .where(
                        Approval.run_id == context.run_id,
                        Approval.tool_call_id == prepared.tool_call_id,
                        Approval.approval_type == "tool",
                        Approval.request_hash == prepared.request_hash,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            db_now = await self._db_now(session)
            if approval is None or approval.status != "approved" or approval.expires_at <= db_now:
                raise ToolApprovalRequired("审批未批准、缺失或已过期，拒绝执行")
            await session.rollback()

    async def complete_call(
        self,
        prepared: PreparedToolCall,
        result: ToolResult,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
        execution_time_ms: int | None = None,
    ) -> ToolExecutionResponse:
        """Persist a completed attempt; a late result can never become success.

        A tool that started before the deadline but finished after it is still a
        real external fact. Its result is persisted (never discarded), but a
        late ``succeeded`` is recorded as ``uncertain`` with the reported outcome
        retained in metadata, and the caller then receives DeadlineExceeded.
        """
        async with self._session_factory() as session:
            run = await self._lock_run(session, context, fence, enforce_deadline=False)
            call_model = (
                await session.execute(
                    select(ToolCallModel)
                    .where(ToolCallModel.id == prepared.tool_call_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if call_model is None or call_model.run_id != context.run_id:
                raise NotFoundError("Tool call not found for this run")
            if call_model.lease_generation != fence.generation:
                # 旧执行者不得向新执行者拥有的工具记录追加成功结果。
                raise LeaseConflictError("Tool call belongs to a stale lease generation")
            if call_model.retry_count != prepared.claim_retry_count:
                # 同一 generation 内也可能发生超时重试；迟到的旧 attempt 不得覆盖新认领。
                raise LeaseConflictError("Tool call was re-claimed by a newer attempt")

            if call_model.status in TERMINAL_CALL_STATUSES:
                latest = await self._latest_result(session, call_model.id)
                if latest is None:
                    raise InvalidStateError("终态工具调用缺少结果记录")
                return self._response_from(
                    call_model, latest, reused=True, provider_id=prepared.provider_tool_call_id
                )

            db_now = await self._db_now(session)
            late = self._deadline_exceeded(context, db_now)
            outcome: ToolOutcome = result.outcome
            error_type = result.error_type
            error_message = result.error_message
            metadata = dict(result.metadata)
            if late:
                metadata["late_after_deadline"] = True
                metadata["reported_outcome"] = result.outcome
                if result.outcome == "succeeded":
                    outcome = "uncertain"
                    error_type = "late_after_deadline"
                    error_message = "工具在 Deadline 后完成，成功结果不得进入成功路径"
                elif result.outcome == "uncertain":
                    error_type = error_type or "tool_result_unknown"

            output = _bounded_output(result.data)
            result_model = await self._insert_result(
                session,
                tool_call_id=call_model.id,
                attempt_number=prepared.attempt_number,
                outcome=outcome,
                output_data=output,
                error_type=error_type,
                error_message=error_message,
                execution_time_ms=execution_time_ms,
                metadata=metadata,
            )
            call_model.status = self._status_for_outcome(outcome)
            call_model.completed_at = db_now
            call_model.updated_at = db_now
            event_type = {
                "succeeded": "tool_call_completed",
                "failed": "tool_call_failed",
                "uncertain": "tool_call_uncertain",
            }[outcome]
            await self._append_event(
                session,
                run,
                fence,
                event_type,
                {
                    "tool_name": call_model.tool_name,
                    "logical_call_id": call_model.logical_call_id,
                    "attempt_number": prepared.attempt_number,
                    "execution_time_ms": execution_time_ms,
                    "error_type": error_type,
                    "late_after_deadline": late,
                    "reported_outcome": result.outcome if late else None,
                },
            )
            response = self._response_from(
                call_model, result_model, reused=False, provider_id=prepared.provider_tool_call_id
            )
            await session.commit()
            if late:
                raise DeadlineExceededError("tool result completed after the execution deadline")
            return response

    async def reconcile_stale_running(
        self,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
    ) -> list[ToolExecutionResponse]:
        """把旧 generation 遗留的 running 调用标记为 uncertain。

        同一 generation 的 running 调用可能正在执行，不能由恢复流程擅自改写；
        只有接管后 generation 已变化的记录才进入此路径。
        """
        responses: list[ToolExecutionResponse] = []
        async with self._session_factory() as session:
            run = await self._lock_run(session, context, fence, enforce_deadline=False)
            calls = (
                (
                    await session.execute(
                        select(ToolCallModel)
                        .where(
                            ToolCallModel.run_id == context.run_id,
                            ToolCallModel.status == "running",
                            ToolCallModel.lease_generation != fence.generation,
                        )
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            db_now = await self._db_now(session)
            for call_model in calls:
                latest = await self._latest_result(session, call_model.id)
                if latest is not None:
                    # A tool result committed before the old executor lost its
                    # lease is a real fact. Reconcile the call status from that
                    # persisted outcome instead of overwriting it as uncertain.
                    recovered_status = self._status_for_outcome(cast(ToolOutcome, latest.outcome))
                    call_model.status = recovered_status
                    call_model.completed_at = db_now
                    call_model.updated_at = db_now
                    event_type = {
                        "completed": "tool_call_completed",
                        "failed": "tool_call_failed",
                        "uncertain": "tool_call_uncertain",
                    }[recovered_status]
                    responses.append(
                        self._response_from(
                            call_model,
                            latest,
                            reused=True,
                            provider_id=call_model.model_tool_call_id,
                        )
                    )
                    await self._append_event(
                        session,
                        run,
                        fence,
                        event_type,
                        {
                            "tool_name": call_model.tool_name,
                            "logical_call_id": call_model.logical_call_id,
                            "attempt_number": latest.attempt_number,
                            "error_type": latest.error_type,
                            "reconciled_from_result": True,
                        },
                    )
                    continue
                attempt = (latest.attempt_number + 1) if latest is not None else 1
                result_model = await self._insert_result(
                    session,
                    tool_call_id=call_model.id,
                    attempt_number=attempt,
                    outcome="uncertain",
                    output_data=None,
                    error_type="lease_taken_over",
                    error_message="执行租约已被接管，旧执行者不再拥有写入权，结果未知",
                    execution_time_ms=None,
                    metadata={},
                )
                call_model.status = "uncertain"
                call_model.completed_at = db_now
                call_model.updated_at = db_now
                await self._append_event(
                    session,
                    run,
                    fence,
                    "tool_call_uncertain",
                    {
                        "tool_name": call_model.tool_name,
                        "logical_call_id": call_model.logical_call_id,
                        "attempt_number": attempt,
                        "error_type": "lease_taken_over",
                    },
                )
                responses.append(
                    self._response_from(
                        call_model,
                        result_model,
                        reused=False,
                        provider_id=call_model.model_tool_call_id,
                    )
                )
            await session.commit()
        return responses

    # ------------------------------------------------------------------ 内部实现
    def _derive_logical_call_id(
        self, context: ToolExecutionContext, call: ProviderToolCall, call_index: int
    ) -> str:
        """由 Run、模型轮次、调用位置和模型调用 ID 派生稳定逻辑调用 ID。

        模型返回的 tool_call_id 只在单次响应内有意义，不能作为跨 Run 全局标识。
        """
        seed = f"{context.run_id}|{context.llm_call_index}|{call_index}|" f"{call.id}|{call.name}"
        return "tc-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:80]

    async def _lock_run(
        self,
        session: AsyncSession,
        context: ToolExecutionContext,
        fence: LeaseFence,
        *,
        enforce_deadline: bool = True,
    ) -> ExecutionRun:
        await lock_active_user_for_execution(session, context.user_id)
        stmt = (
            select(ExecutionRun, Task.user_id)
            .join(Task, Task.id == ExecutionRun.task_id)
            .where(ExecutionRun.id == context.run_id)
            .with_for_update(of=ExecutionRun)
        )
        row = (await session.execute(stmt)).one_or_none()
        if row is None:
            raise NotFoundError("Execution run not found")
        run: ExecutionRun = row[0]
        task_user_id: uuid.UUID = row[1]
        # 归属由数据库 JOIN 校验，不信任客户端提供 user_id。
        if run.task_id != context.task_id or task_user_id != context.user_id:
            raise NotFoundError("Execution run not found")
        if run.execution_owner != fence.owner or run.lease_generation != fence.generation:
            raise LeaseConflictError("Lease fence no longer valid")
        if run.status not in EXECUTABLE_RUN_STATUSES:
            raise InvalidStateError("Run is not executable (terminal or not started)")
        # 行锁已经获取；必须使用锁后的数据库时间判断租约是否过期。
        db_now = await self._db_now(session)
        if run.lease_expires_at is None or run.lease_expires_at <= db_now:
            raise LeaseConflictError("Execution lease has expired")
        if (
            context.deadline_at is not None
            and enforce_deadline
            and self._deadline_exceeded(context, db_now)
        ):
            raise DeadlineExceededError("execution deadline exceeded before tool operation")
        return run

    @staticmethod
    def _deadline_exceeded(context: ToolExecutionContext, db_now: datetime) -> bool:
        if context.deadline_at is None:
            return False
        deadline = context.deadline_at
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        return db_now >= deadline.astimezone(UTC)

    async def _check_tool_budget(
        self,
        session: AsyncSession,
        context: ToolExecutionContext,
        limits: ToolCallLimits | None,
    ) -> None:
        if limits is None:
            return
        # 只统计真实占用执行额度的逻辑调用：已开始/终态调用，以及已 prepare
        # 等待执行的 pending 调用。被 prepare 阶段拒绝的审计行不消耗执行额度。
        active_condition = or_(
            ToolCallModel.started_at.is_not(None),
            ToolCallModel.status == "pending",
        )
        if limits.max_tool_calls is not None:
            count = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(ToolCallModel)
                        .where(
                            ToolCallModel.run_id == context.run_id,
                            active_condition,
                        )
                    )
                ).scalar_one()
            )
            if count >= limits.max_tool_calls:
                raise ToolBudgetExceeded(scope="run", limit=limits.max_tool_calls, count=count)
        if limits.max_tool_calls_per_step is not None and context.step_id is not None:
            count = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(ToolCallModel)
                        .where(
                            ToolCallModel.run_id == context.run_id,
                            ToolCallModel.step_id == context.step_id,
                            active_condition,
                        )
                    )
                ).scalar_one()
            )
            if count >= limits.max_tool_calls_per_step:
                raise ToolBudgetExceeded(
                    scope="step",
                    limit=limits.max_tool_calls_per_step,
                    count=count,
                )

    async def _check_step(self, session: AsyncSession, context: ToolExecutionContext) -> None:
        if context.step_id is None:
            return
        step = (
            await session.execute(
                select(ExecutionStep.id).where(
                    ExecutionStep.id == context.step_id,
                    ExecutionStep.run_id == context.run_id,
                    ExecutionStep.plan_version == context.plan_version,
                )
            )
        ).scalar_one_or_none()
        if step is None:
            raise NotFoundError("Execution step not found for this run")

    async def _find_existing(
        self,
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        logical_call_id: str,
        idempotency_key: str,
    ) -> ToolCallModel | None:
        by_logical = (
            await session.execute(
                select(ToolCallModel).where(
                    ToolCallModel.run_id == run_id,
                    ToolCallModel.logical_call_id == logical_call_id,
                )
            )
        ).scalar_one_or_none()
        by_key = (
            await session.execute(
                select(ToolCallModel).where(ToolCallModel.idempotency_key == idempotency_key)
            )
        ).scalar_one_or_none()
        if by_logical is not None and by_key is not None and by_logical.id != by_key.id:
            raise ToolIdempotencyConflict("逻辑调用与幂等键分别命中了不同记录，拒绝复用")
        return by_logical or by_key

    async def _prepare_existing_pending(
        self,
        session: AsyncSession,
        *,
        existing: ToolCallModel,
        definition: ToolDefinition,
        context: ToolExecutionContext,
        fence: LeaseFence,
        params: dict[str, Any],
        validated: BaseModel,
        request_hash: str,
        idem_key: str,
    ) -> PreparedToolCall:
        """计划路径的幂等复用：pending 保持 pending，终态只复用，running 不重复执行。"""
        if (
            existing.run_id != context.run_id
            or existing.tool_name != definition.name
            or existing.request_hash != request_hash
        ):
            raise ToolIdempotencyConflict("相同幂等键对应了不同参数指纹，拒绝复用")

        latest = await self._latest_result(session, existing.id)
        db_now = await self._db_now(session)

        if existing.status == "completed":
            if latest is None:
                raise InvalidStateError("已完成的工具调用缺少结果记录")
            return self._terminal_prepared(
                existing, latest, provider_id=existing.model_tool_call_id
            )
        if existing.status == "failed":
            if latest is None:
                raise InvalidStateError("失败的工具调用缺少结果记录")
            return self._terminal_prepared(
                existing, latest, provider_id=existing.model_tool_call_id
            )
        if existing.status in {"timeout", "uncertain"}:
            if latest is None:
                raise InvalidStateError("未知结果调用缺少结果记录")
            # uncertain 不得被直接视为安全可重试；03-B 没有 Replanner。
            return self._terminal_prepared(
                existing, latest, provider_id=existing.model_tool_call_id
            )
        if existing.status == "pending":
            attempt = (latest.attempt_number + 1) if latest is not None else 1
            return PreparedToolCall(
                tool_call_id=existing.id,
                provider_tool_call_id=existing.model_tool_call_id,
                logical_call_id=existing.logical_call_id,
                tool_name=definition.name,
                parameters=params,
                request_hash=request_hash,
                idempotency_key=idem_key,
                attempt_number=attempt,
                timeout_seconds=definition.timeout_seconds,
                max_retries=definition.max_retries,
                claim_retry_count=existing.retry_count,
                requires_approval=definition.requires_approval,
                validated_params=validated,
                phase="prepared",
            )
        if existing.status == "running":
            stale_generation = existing.lease_generation != fence.generation
            started_at = existing.started_at
            timed_out = (
                started_at is not None
                and started_at + timedelta(seconds=existing.timeout_seconds) <= db_now
            )
            if not stale_generation and not timed_out:
                raise ToolConcurrentExecution("同一逻辑工具调用正在执行中")
            attempt = (latest.attempt_number + 1) if latest is not None else 1
            stale_result = await self._insert_result(
                session,
                tool_call_id=existing.id,
                attempt_number=attempt,
                outcome="uncertain",
                output_data=None,
                error_type="tool_timeout" if timed_out else "lease_taken_over",
                error_message=(
                    "上一次尝试超时，结果未知"
                    if timed_out
                    else "执行租约已被接管，旧执行者结果未知"
                ),
                execution_time_ms=None,
                metadata={},
            )
            existing.status = "uncertain"
            existing.completed_at = db_now
            existing.updated_at = db_now
            await self._append_event(
                session,
                await self._lock_run(session, context, fence),
                fence,
                "tool_call_uncertain",
                {
                    "tool_name": existing.tool_name,
                    "logical_call_id": existing.logical_call_id,
                    "attempt_number": attempt,
                    "error_type": stale_result.error_type,
                },
            )
            return self._terminal_prepared(
                existing, stale_result, provider_id=existing.model_tool_call_id
            )
        raise InvalidStateError(f"未知的工具调用状态: {existing.status}")

    async def _prepare_existing(
        self,
        session: AsyncSession,
        *,
        run: ExecutionRun,
        existing: ToolCallModel,
        definition: ToolDefinition,
        model_tool_call_id: str | None,
        context: ToolExecutionContext,
        fence: LeaseFence,
        params: dict[str, Any],
        validated: BaseModel,
        request_hash: str,
        idem_key: str,
        retry_failed: bool,
    ) -> PreparedToolCall:
        if (
            existing.run_id != context.run_id
            or existing.tool_name != definition.name
            or existing.request_hash != request_hash
        ):
            raise ToolIdempotencyConflict("相同幂等键对应了不同参数指纹，拒绝复用")

        latest = await self._latest_result(session, existing.id)
        db_now = await self._db_now(session)

        if existing.status == "completed":
            if latest is None:
                raise InvalidStateError("已完成的工具调用缺少结果记录")
            return self._terminal_prepared(existing, latest, provider_id=model_tool_call_id)

        if existing.status == "failed":
            if latest is None:
                raise InvalidStateError("失败的工具调用缺少结果记录")
            if not retry_failed or not definition.supports_idempotency:
                return self._terminal_prepared(existing, latest, provider_id=model_tool_call_id)
            if existing.retry_count >= existing.max_retries:
                return self._terminal_prepared(existing, latest, provider_id=model_tool_call_id)
            return await self._claim_retry(
                session,
                run,
                existing,
                latest,
                context=context,
                fence=fence,
                params=params,
                definition=definition,
                validated=validated,
                idem_key=idem_key,
                db_now=db_now,
            )

        if existing.status in {"timeout", "uncertain"}:
            if latest is None:
                raise InvalidStateError("未知结果调用缺少结果记录")
            if not definition.supports_idempotency or existing.retry_count >= existing.max_retries:
                return self._terminal_prepared(existing, latest, provider_id=model_tool_call_id)
            return await self._claim_retry(
                session,
                run,
                existing,
                latest,
                context=context,
                fence=fence,
                params=params,
                definition=definition,
                validated=validated,
                idem_key=idem_key,
                db_now=db_now,
            )

        if existing.status == "pending":
            attempt = (latest.attempt_number + 1) if latest is not None else 1
            existing.status = "running"
            existing.lease_generation = fence.generation
            existing.started_at = db_now
            existing.completed_at = None
            existing.updated_at = db_now
            await self._append_event(
                session,
                run,
                fence,
                "tool_call_started",
                {
                    "tool_name": definition.name,
                    "logical_call_id": existing.logical_call_id,
                    "attempt_number": attempt,
                    "retry": False,
                },
            )
            return PreparedToolCall(
                tool_call_id=existing.id,
                provider_tool_call_id=model_tool_call_id,
                logical_call_id=existing.logical_call_id,
                tool_name=definition.name,
                parameters=params,
                request_hash=request_hash,
                idempotency_key=idem_key,
                attempt_number=attempt,
                timeout_seconds=definition.timeout_seconds,
                max_retries=definition.max_retries,
                claim_retry_count=existing.retry_count,
                requires_approval=definition.requires_approval,
                validated_params=validated,
                phase="started",
            )

        if existing.status == "running":
            stale_generation = existing.lease_generation != fence.generation
            started_at = existing.started_at
            timed_out = (
                started_at is not None
                and started_at + timedelta(seconds=existing.timeout_seconds) <= db_now
            )
            if not stale_generation and not timed_out:
                # 同一执行者尚未超时的并发重复调用必须拒绝，避免重复副作用。
                raise ToolConcurrentExecution("同一逻辑工具调用正在执行中")

            # 旧 generation 或超时：结果未知，先写 uncertain，绝不写成 failed。
            stale_attempt = (latest.attempt_number + 1) if latest is not None else 1
            stale_result = await self._insert_result(
                session,
                tool_call_id=existing.id,
                attempt_number=stale_attempt,
                outcome="uncertain",
                output_data=None,
                error_type="tool_timeout" if timed_out else "lease_taken_over",
                error_message=(
                    "上一次尝试超时，结果未知"
                    if timed_out
                    else "执行租约已被接管，旧执行者结果未知"
                ),
                execution_time_ms=None,
                metadata={},
            )
            existing.status = "uncertain"
            existing.completed_at = db_now
            existing.updated_at = db_now
            await self._append_event(
                session,
                run,
                fence,
                "tool_call_uncertain",
                {
                    "tool_name": existing.tool_name,
                    "logical_call_id": existing.logical_call_id,
                    "attempt_number": stale_attempt,
                    "error_type": stale_result.error_type,
                },
            )
            if not definition.supports_idempotency or existing.retry_count >= existing.max_retries:
                return self._terminal_prepared(
                    existing, stale_result, provider_id=model_tool_call_id
                )
            return await self._claim_retry(
                session,
                run,
                existing,
                stale_result,
                context=context,
                fence=fence,
                params=params,
                definition=definition,
                validated=validated,
                idem_key=idem_key,
                db_now=db_now,
                next_attempt=stale_attempt + 1,
            )

        raise InvalidStateError(f"未知的工具调用状态: {existing.status}")

    async def _claim_retry(
        self,
        session: AsyncSession,
        run: ExecutionRun,
        existing: ToolCallModel,
        latest: ToolResultModel,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
        params: dict[str, Any],
        definition: ToolDefinition,
        validated: BaseModel,
        idem_key: str,
        db_now: datetime,
        next_attempt: int | None = None,
    ) -> PreparedToolCall:
        attempt = next_attempt or (latest.attempt_number + 1)
        existing.status = "running"
        existing.retry_count += 1
        existing.lease_generation = fence.generation
        existing.started_at = db_now
        existing.completed_at = None
        existing.updated_at = db_now
        await self._append_event(
            session,
            run,
            fence,
            "tool_call_started",
            {
                "tool_name": definition.name,
                "logical_call_id": existing.logical_call_id,
                "attempt_number": attempt,
                "retry": True,
            },
        )
        return PreparedToolCall(
            tool_call_id=existing.id,
            provider_tool_call_id=existing.model_tool_call_id,
            logical_call_id=existing.logical_call_id,
            tool_name=definition.name,
            parameters=params,
            request_hash=existing.request_hash,
            idempotency_key=idem_key,
            attempt_number=attempt,
            timeout_seconds=definition.timeout_seconds,
            max_retries=definition.max_retries,
            claim_retry_count=existing.retry_count,
            validated_params=validated,
            phase="started",
        )

    def _terminal_prepared(
        self,
        existing: ToolCallModel,
        result: ToolResultModel,
        *,
        provider_id: str | None,
    ) -> PreparedToolCall:
        response = self._response_from(existing, result, reused=True, provider_id=provider_id)
        return PreparedToolCall(
            tool_call_id=existing.id,
            provider_tool_call_id=provider_id,
            logical_call_id=existing.logical_call_id,
            tool_name=existing.tool_name,
            parameters=dict(existing.input_params),
            request_hash=existing.request_hash,
            idempotency_key=existing.idempotency_key or "",
            attempt_number=result.attempt_number,
            timeout_seconds=existing.timeout_seconds,
            max_retries=existing.max_retries,
            claim_retry_count=existing.retry_count,
            requires_approval=existing.requires_approval,
            validated_params=None,
            terminal=response,
            phase="terminal",
        )

    async def _record_rejection(
        self,
        *,
        model_tool_call_id: str | None,
        tool_name: str,
        context: ToolExecutionContext,
        fence: LeaseFence,
        logical_id: str,
        params: dict[str, Any],
        request_hash: str,
        idem_key: str,
        definition: ToolDefinition | None,
        error_type: str,
        error_message: str,
    ) -> PreparedToolCall:
        """在数据库留下拒绝审计，但不执行任何工具。"""
        for _ in range(2):
            try:
                async with self._session_factory() as session:
                    run = await self._lock_run(session, context, fence)
                    await self._check_step(session, context)
                    existing = await self._find_existing(
                        session,
                        run_id=context.run_id,
                        logical_call_id=logical_id,
                        idempotency_key=idem_key,
                    )
                    if existing is not None:
                        if (
                            existing.run_id != context.run_id
                            or existing.request_hash != request_hash
                        ):
                            raise ToolIdempotencyConflict("相同幂等键对应了不同参数指纹，拒绝复用")
                        latest = await self._latest_result(session, existing.id)
                        if latest is not None:
                            return self._terminal_prepared(
                                existing, latest, provider_id=model_tool_call_id
                            )
                        raise ToolConcurrentExecution("同一逻辑调用已有未完成的执行记录")

                    db_now = await self._db_now(session)
                    model = await self._insert_call(
                        session,
                        model_tool_call_id=model_tool_call_id,
                        tool_name=tool_name,
                        context=context,
                        fence=fence,
                        logical_id=logical_id,
                        params=params,
                        request_hash=request_hash,
                        idem_key=idem_key,
                        definition=definition,
                        status="failed",
                        started_at=None,
                        completed_at=db_now,
                    )
                    result_model = await self._insert_result(
                        session,
                        tool_call_id=model.id,
                        attempt_number=1,
                        outcome="failed",
                        output_data=None,
                        error_type=error_type,
                        error_message=error_message,
                        execution_time_ms=None,
                        metadata={},
                    )
                    await self._append_event(
                        session,
                        run,
                        fence,
                        "tool_call_rejected",
                        {
                            "tool_name": model.tool_name,
                            "logical_call_id": logical_id,
                            "attempt_number": 1,
                            "error_type": error_type,
                        },
                    )
                    response = self._response_from(
                        model, result_model, reused=False, provider_id=model_tool_call_id
                    )
                    prepared = PreparedToolCall(
                        tool_call_id=model.id,
                        provider_tool_call_id=model_tool_call_id,
                        logical_call_id=logical_id,
                        tool_name=model.tool_name,
                        parameters=params,
                        request_hash=request_hash,
                        idempotency_key=idem_key,
                        attempt_number=1,
                        timeout_seconds=model.timeout_seconds,
                        max_retries=model.max_retries,
                        claim_retry_count=model.retry_count,
                        requires_approval=model.requires_approval,
                        validated_params=None,
                        terminal=response,
                        phase="terminal",
                    )
                    await session.commit()
                    return prepared
            except IntegrityError:
                continue
        raise ToolConcurrentExecution("并发写入拒绝记录冲突")

    async def _insert_call(
        self,
        session: AsyncSession,
        *,
        model_tool_call_id: str | None,
        tool_name: str,
        context: ToolExecutionContext,
        fence: LeaseFence,
        logical_id: str,
        params: dict[str, Any],
        request_hash: str,
        idem_key: str,
        definition: ToolDefinition | None,
        status: str,
        started_at: datetime | None,
        completed_at: datetime | None = None,
    ) -> ToolCallModel:
        model = ToolCallModel(
            run_id=context.run_id,
            step_id=context.step_id,
            logical_call_id=logical_id,
            model_tool_call_id=model_tool_call_id,
            tool_name=definition.name if definition is not None else tool_name,
            tool_version=definition.version if definition is not None else None,
            request_hash=request_hash,
            idempotency_key=idem_key,
            cross_run_idempotency_key=None,
            input_params=params,
            status=status,
            retry_count=0,
            max_retries=definition.max_retries if definition is not None else 0,
            retry_policy=None,
            timeout_seconds=definition.timeout_seconds if definition is not None else 2,
            risk_level=definition.risk_level if definition is not None else "low",
            requires_approval=(definition.requires_approval if definition is not None else False),
            supports_idempotency=(
                definition.supports_idempotency if definition is not None else False
            ),
            lease_generation=fence.generation,
            started_at=started_at,
            completed_at=completed_at,
        )
        session.add(model)
        await session.flush()
        return model

    async def _insert_result(
        self,
        session: AsyncSession,
        *,
        tool_call_id: uuid.UUID,
        attempt_number: int,
        outcome: str,
        output_data: dict[str, Any] | None,
        error_type: str | None,
        error_message: str | None,
        execution_time_ms: int | None,
        metadata: Mapping[str, Any],
    ) -> ToolResultModel:
        raw_response = {"metadata": dict(metadata)} if metadata else None
        model = ToolResultModel(
            tool_call_id=tool_call_id,
            attempt_number=attempt_number,
            outcome=outcome,
            output_data=output_data,
            error_type=(error_type[:50] if error_type else None),
            error_message=_truncate_error(error_message),
            execution_time_ms=execution_time_ms,
            raw_response=raw_response,
        )
        session.add(model)
        await session.flush()
        return model

    async def _append_event(
        self,
        session: AsyncSession,
        run: ExecutionRun,
        fence: LeaseFence,
        event_type: str,
        data: dict[str, Any],
    ) -> None:
        await TaskEventRepository(session).append_run_event(
            run_id=run.id,
            event_type=event_type,
            event_source=self._event_source,
            event_data=data,
            fence=fence,
        )

    async def _latest_result(
        self, session: AsyncSession, tool_call_id: uuid.UUID
    ) -> ToolResultModel | None:
        return (
            await session.execute(
                select(ToolResultModel)
                .where(ToolResultModel.tool_call_id == tool_call_id)
                .order_by(ToolResultModel.attempt_number.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _db_now(self, session: AsyncSession) -> datetime:
        """使用数据库真实当前时间，避免事务开始时间/应用时钟漂移影响租约与超时判断。"""
        return cast(datetime, (await session.execute(select(func.clock_timestamp()))).scalar_one())

    @staticmethod
    def _status_for_outcome(outcome: ToolOutcome) -> str:
        return {
            "succeeded": "completed",
            "failed": "failed",
            "uncertain": "uncertain",
        }[outcome]

    def _response_from(
        self,
        call: ToolCallModel,
        result: ToolResultModel,
        *,
        reused: bool,
        provider_id: str | None,
    ) -> ToolExecutionResponse:
        outcome = cast(ToolOutcome, result.outcome)
        return ToolExecutionResponse(
            tool_call_id=call.id,
            provider_tool_call_id=provider_id,
            logical_call_id=call.logical_call_id,
            tool_name=call.tool_name,
            attempt_number=result.attempt_number,
            outcome=outcome,
            data=result.output_data,
            error_type=result.error_type,
            error_message=result.error_message,
            execution_time_ms=result.execution_time_ms,
            reused=reused,
        )
