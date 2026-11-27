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
from datetime import datetime, timedelta
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import InvalidStateError, LeaseConflictError, NotFoundError
from app.core.idempotency import build_tool_idempotency_key, build_tool_request_hash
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
from app.tools.exceptions import (
    ToolConcurrentExecution,
    ToolIdempotencyConflict,
    ToolValidationError,
)
from app.tools.registry import ToolRegistry
from app.tools.schemas import ToolContext, ToolDefinition, ToolOutcome, ToolResult

EXECUTABLE_RUN_STATUSES = ("running", "waiting_approval")
TERMINAL_CALL_STATUSES = ("completed", "failed", "timeout", "uncertain")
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

    def __post_init__(self) -> None:
        if not self.step_logical_id or len(self.step_logical_id) > 100:
            raise ValueError("step_logical_id 必须为 1-100 个字符")
        if self.llm_call_index < 1:
            raise ValueError("llm_call_index 必须 >= 1")
        if self.plan_version < 1:
            raise ValueError("plan_version 必须 >= 1")


class ToolExecutionResponse(BaseModel):
    """统一的工具执行结果，可直接转换为 Provider 的 tool 消息。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool_call_id: uuid.UUID
    provider_tool_call_id: str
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


@dataclass(frozen=True)
class PreparedToolCall:
    """已提交到数据库、可以安全执行的逻辑调用。"""

    tool_call_id: uuid.UUID
    provider_tool_call_id: str
    logical_call_id: str
    tool_name: str
    parameters: dict[str, Any]
    request_hash: str
    idempotency_key: str
    attempt_number: int
    timeout_seconds: int
    max_retries: int
    claim_retry_count: int
    validated_params: BaseModel | None = None
    terminal: ToolExecutionResponse | None = None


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
        if prepared.validated_params is None:
            raise InvalidStateError("工具参数未完成校验")

        tool = self._registry.get(prepared.tool_name)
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
        """校验工具与参数，并在一个短事务内创建/认领逻辑调用。"""
        logical_id = logical_call_id or self._derive_logical_call_id(context, call, call_index)
        if len(logical_id) > 100:
            raise ValueError("logical_call_id 不能超过 100 个字符")
        params = dict(call.arguments)
        tool = self._registry.try_get(call.name)

        if tool is None:
            request_hash = build_tool_request_hash(
                tool_name=call.name, tool_version=None, params=params
            )
            idem_key = build_tool_idempotency_key(
                run_id=context.run_id,
                step_logical_id=context.step_logical_id,
                tool_name=call.name,
                params=params,
            )
            return await self._record_rejection(
                call=call,
                context=context,
                fence=fence,
                logical_id=logical_id,
                params=params,
                request_hash=request_hash,
                idem_key=idem_key,
                definition=None,
                error_type="tool_not_found",
                error_message="模型请求了未注册的工具，已拒绝执行",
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
            return await self._record_rejection(
                call=call,
                context=context,
                fence=fence,
                logical_id=logical_id,
                params=params,
                request_hash=request_hash,
                idem_key=idem_key,
                definition=definition,
                error_type="validation_error",
                error_message=str(exc),
            )

        if definition.has_external_side_effects and not self._policy.allow_external_side_effects:
            return await self._record_rejection(
                call=call,
                context=context,
                fence=fence,
                logical_id=logical_id,
                params=params,
                request_hash=request_hash,
                idem_key=idem_key,
                definition=definition,
                error_type="external_side_effects_not_permitted",
                error_message="本轮不允许执行具有外部副作用的工具",
            )
        if definition.requires_approval and not self._policy.approval_supported:
            return await self._record_rejection(
                call=call,
                context=context,
                fence=fence,
                logical_id=logical_id,
                params=params,
                request_hash=request_hash,
                idem_key=idem_key,
                definition=definition,
                error_type="approval_required",
                error_message="该工具需要人工审批，本轮没有审批执行链路，已拒绝执行",
            )
        if definition.risk_level not in self._policy.allowed_risk_levels:
            return await self._record_rejection(
                call=call,
                context=context,
                fence=fence,
                logical_id=logical_id,
                params=params,
                request_hash=request_hash,
                idem_key=idem_key,
                definition=definition,
                error_type="risk_level_not_permitted",
                error_message="该工具风险等级不允许自动执行",
            )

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
                        prepared = await self._prepare_existing(
                            session,
                            run=run,
                            existing=existing,
                            definition=definition,
                            call=call,
                            context=context,
                            fence=fence,
                            params=params,
                            validated=validated,
                            request_hash=request_hash,
                            idem_key=idem_key,
                            retry_failed=retry_failed,
                        )
                        await session.commit()
                        return prepared

                    db_now = await self._db_now(session)
                    model = await self._insert_call(
                        session,
                        call=call,
                        context=context,
                        fence=fence,
                        logical_id=logical_id,
                        params=params,
                        request_hash=request_hash,
                        idem_key=idem_key,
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
                            "logical_call_id": logical_id,
                            "attempt_number": 1,
                            "retry": False,
                        },
                    )
                    await session.commit()
                    return PreparedToolCall(
                        tool_call_id=model.id,
                        provider_tool_call_id=call.id,
                        logical_call_id=logical_id,
                        tool_name=definition.name,
                        parameters=params,
                        request_hash=request_hash,
                        idempotency_key=idem_key,
                        attempt_number=1,
                        timeout_seconds=definition.timeout_seconds,
                        max_retries=definition.max_retries,
                        claim_retry_count=0,
                        validated_params=validated,
                    )
            except IntegrityError:
                # 唯一约束竞争：另一个执行者已创建同一逻辑调用，回到循环读取既有记录。
                continue
        raise ToolConcurrentExecution("并发创建工具调用冲突，请稍后重试")

    async def complete_call(
        self,
        prepared: PreparedToolCall,
        result: ToolResult,
        *,
        context: ToolExecutionContext,
        fence: LeaseFence,
        execution_time_ms: int | None = None,
    ) -> ToolExecutionResponse:
        """在独立短事务中持久化结果，并更新逻辑调用终态。"""
        async with self._session_factory() as session:
            run = await self._lock_run(session, context, fence)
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
            output = _bounded_output(result.data)
            result_model = await self._insert_result(
                session,
                tool_call_id=call_model.id,
                attempt_number=prepared.attempt_number,
                outcome=result.outcome,
                output_data=output,
                error_type=result.error_type,
                error_message=result.error_message,
                execution_time_ms=execution_time_ms,
                metadata=result.metadata,
            )
            call_model.status = self._status_for_outcome(result.outcome)
            call_model.completed_at = db_now
            call_model.updated_at = db_now
            event_type = {
                "succeeded": "tool_call_completed",
                "failed": "tool_call_failed",
                "uncertain": "tool_call_uncertain",
            }[result.outcome]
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
                    "error_type": result.error_type,
                },
            )
            response = self._response_from(
                call_model, result_model, reused=False, provider_id=prepared.provider_tool_call_id
            )
            await session.commit()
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
            run = await self._lock_run(session, context, fence)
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
                        provider_id=(call_model.model_tool_call_id or call_model.logical_call_id),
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
    ) -> ExecutionRun:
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
        return run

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

    async def _prepare_existing(
        self,
        session: AsyncSession,
        *,
        run: ExecutionRun,
        existing: ToolCallModel,
        definition: ToolDefinition,
        call: ProviderToolCall,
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
            return self._terminal_prepared(existing, latest, call=call)

        if existing.status == "failed":
            if latest is None:
                raise InvalidStateError("失败的工具调用缺少结果记录")
            if not retry_failed or not definition.supports_idempotency:
                return self._terminal_prepared(existing, latest, call=call)
            if existing.retry_count >= existing.max_retries:
                return self._terminal_prepared(existing, latest, call=call)
            return await self._claim_retry(
                session,
                run,
                existing,
                latest,
                call=call,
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
                return self._terminal_prepared(existing, latest, call=call)
            return await self._claim_retry(
                session,
                run,
                existing,
                latest,
                call=call,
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
                provider_tool_call_id=call.id,
                logical_call_id=existing.logical_call_id,
                tool_name=definition.name,
                parameters=params,
                request_hash=request_hash,
                idempotency_key=idem_key,
                attempt_number=attempt,
                timeout_seconds=definition.timeout_seconds,
                max_retries=definition.max_retries,
                claim_retry_count=existing.retry_count,
                validated_params=validated,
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
                return self._terminal_prepared(existing, stale_result, call=call)
            return await self._claim_retry(
                session,
                run,
                existing,
                stale_result,
                call=call,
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
        call: ProviderToolCall,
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
            provider_tool_call_id=call.id,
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
        )

    def _terminal_prepared(
        self,
        existing: ToolCallModel,
        result: ToolResultModel,
        *,
        call: ProviderToolCall,
    ) -> PreparedToolCall:
        response = self._response_from(existing, result, reused=True, provider_id=call.id)
        return PreparedToolCall(
            tool_call_id=existing.id,
            provider_tool_call_id=call.id,
            logical_call_id=existing.logical_call_id,
            tool_name=existing.tool_name,
            parameters=dict(existing.input_params),
            request_hash=existing.request_hash,
            idempotency_key=existing.idempotency_key or "",
            attempt_number=result.attempt_number,
            timeout_seconds=existing.timeout_seconds,
            max_retries=existing.max_retries,
            claim_retry_count=existing.retry_count,
            validated_params=None,
            terminal=response,
        )

    async def _record_rejection(
        self,
        *,
        call: ProviderToolCall,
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
                            return self._terminal_prepared(existing, latest, call=call)
                        raise ToolConcurrentExecution("同一逻辑调用已有未完成的执行记录")

                    db_now = await self._db_now(session)
                    model = await self._insert_call(
                        session,
                        call=call,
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
                        model, result_model, reused=False, provider_id=call.id
                    )
                    prepared = PreparedToolCall(
                        tool_call_id=model.id,
                        provider_tool_call_id=call.id,
                        logical_call_id=logical_id,
                        tool_name=model.tool_name,
                        parameters=params,
                        request_hash=request_hash,
                        idempotency_key=idem_key,
                        attempt_number=1,
                        timeout_seconds=model.timeout_seconds,
                        max_retries=model.max_retries,
                        claim_retry_count=model.retry_count,
                        validated_params=None,
                        terminal=response,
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
        call: ProviderToolCall,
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
            model_tool_call_id=call.id,
            tool_name=definition.name if definition is not None else call.name,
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
        provider_id: str,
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
