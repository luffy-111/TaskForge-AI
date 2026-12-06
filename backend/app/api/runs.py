"""Run、执行步骤、工具审计与 SSE 事件流接口（Batch 04-A / 04-B）。"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import (
    get_current_user,
    get_db,
    get_session_factory,
    get_settings,
    get_sse_manager,
    get_sse_principal,
)
from app.core.config import Settings
from app.core.exceptions import InvalidRequestError, RateLimitedError, ServiceUnavailableError
from app.core.responses import success
from app.models.execution_step import ExecutionStep
from app.models.tool_call import ToolCall
from app.models.tool_result import ToolResult
from app.models.user import User
from app.schemas.common import ErrorEnvelope, PageData, SuccessEnvelope
from app.schemas.run import (
    ExecutionStepOut,
    RunDetail,
    RunListItem,
    RunTokenUsage,
    ToolCallOut,
    ToolResultOut,
)
from app.services.event_query import RunEventQueryService
from app.services.public_view import (
    public_error_message,
    public_token_usage,
    public_tool_input,
    public_tool_output,
)
from app.services.run_query import RunQueryService
from app.services.sse import (
    AcquireResult,
    SSEConnectionManager,
    SSEPrincipal,
    SSEResponse,
    SSEStreamService,
)

router = APIRouter(tags=["runs"])

_LAST_EVENT_ID_RE = re.compile(r"^[0-9]{1,10}$")
_MAX_EVENT_SEQUENCE = 2_147_483_647  # PostgreSQL INTEGER 上限

_SSE_ERRORS: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorEnvelope, "description": "非法的 Last-Event-ID"},
    401: {"model": ErrorEnvelope, "description": "需要认证"},
    403: {"model": ErrorEnvelope, "description": "账户不可用"},
    404: {"model": ErrorEnvelope, "description": "资源不存在"},
    429: {"model": ErrorEnvelope, "description": "SSE 并发连接超限"},
    503: {"model": ErrorEnvelope, "description": "服务停机或全局 SSE 连接容量不足"},
}


def _parse_last_event_id(raw: str | None) -> int:
    """严格解析 Last-Event-ID；非法格式、负数、越界一律 400。"""
    if raw is None:
        return 0
    value = raw.strip()
    if not _LAST_EVENT_ID_RE.fullmatch(value):
        raise InvalidRequestError("Invalid Last-Event-ID")
    parsed = int(value)
    if parsed > _MAX_EVENT_SEQUENCE:
        raise InvalidRequestError("Invalid Last-Event-ID")
    return parsed


_AUTH_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope, "description": "需要认证"},
    404: {"model": ErrorEnvelope, "description": "资源不存在"},
    422: {"model": ErrorEnvelope, "description": "参数校验失败"},
}


@router.get(
    "/tasks/{task_id}/runs",
    response_model=SuccessEnvelope[PageData[RunListItem]],
    responses=_AUTH_ERRORS,
)
async def list_task_runs(
    task_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = RunQueryService(db, current_user.id)
    runs, total = await service.list_runs_for_task(task_id=task_id, page=page, page_size=page_size)
    data = PageData[RunListItem](
        items=[RunListItem.model_validate(run) for run in runs],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size if page_size else 0,
    )
    return JSONResponse(status_code=200, content=success(data.model_dump(mode="json")))


@router.get(
    "/runs/{run_id}",
    response_model=SuccessEnvelope[RunDetail],
    responses=_AUTH_ERRORS,
)
async def get_run(
    run_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = RunQueryService(db, current_user.id)
    run = await service.get_run(run_id)
    usage = public_token_usage(run.token_usage)
    detail = RunDetail(
        **RunListItem.model_validate(run).model_dump(),
        task_id=run.task_id,
        token_usage=RunTokenUsage.model_validate(usage) if usage is not None else None,
        tool_history_status=_tool_history_status(run),
    )
    return JSONResponse(status_code=200, content=success(detail.model_dump(mode="json")))


@router.get(
    "/runs/{run_id}/steps",
    response_model=SuccessEnvelope[PageData[ExecutionStepOut]],
    responses=_AUTH_ERRORS,
)
async def list_run_steps(
    run_id: uuid.UUID,
    plan_version: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = RunQueryService(db, current_user.id)
    steps, total = await service.list_steps(
        run_id=run_id,
        plan_version=plan_version,
        page=page,
        page_size=page_size,
    )
    data = PageData[ExecutionStepOut](
        items=[_step_out(step) for step in steps],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size if page_size else 0,
    )
    return JSONResponse(status_code=200, content=success(data.model_dump(mode="json")))


@router.get(
    "/runs/{run_id}/tool-calls",
    response_model=SuccessEnvelope[PageData[ToolCallOut]],
    responses=_AUTH_ERRORS,
)
async def list_run_tool_calls(
    run_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = RunQueryService(db, current_user.id)
    calls, total = await service.list_tool_calls(run_id=run_id, page=page, page_size=page_size)
    data = PageData[ToolCallOut](
        items=[_tool_call_out(call) for call in calls],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size if page_size else 0,
    )
    return JSONResponse(status_code=200, content=success(data.model_dump(mode="json")))


@router.get(
    "/runs/{run_id}/tool-results",
    response_model=SuccessEnvelope[PageData[ToolResultOut]],
    responses=_AUTH_ERRORS,
)
async def list_run_tool_results(
    run_id: uuid.UUID,
    tool_call_id: uuid.UUID | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = RunQueryService(db, current_user.id)
    results, total = await service.list_tool_results(
        run_id=run_id,
        tool_call_id=tool_call_id,
        page=page,
        page_size=page_size,
    )
    data = PageData[ToolResultOut](
        items=[_tool_result_out(result, tool_name) for result, tool_name in results],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size if page_size else 0,
    )
    return JSONResponse(status_code=200, content=success(data.model_dump(mode="json")))


@router.get(
    "/runs/{run_id}/stream",
    summary="Stream run execution events (SSE)",
    response_class=StreamingResponse,
    responses={
        **_SSE_ERRORS,
        200: {
            "description": "text/event-stream",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
    },
)
async def stream_run_events(
    run_id: uuid.UUID,
    request: Request,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    principal: SSEPrincipal = Depends(get_sse_principal),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    settings: Settings = Depends(get_settings),
    manager: SSEConnectionManager = Depends(get_sse_manager),
) -> StreamingResponse:
    """认证、归属与初始游标校验全部在发送响应头之前完成。

    流内只读取 PostgreSQL 已持久化事件；断开、重连与历史重放都不会触发
    Agent 执行、租约获取或任务状态变更。
    """
    cursor = _parse_last_event_id(last_event_id)
    query = RunEventQueryService(session_factory)
    access = await query.get_access(run_id=run_id, user_id=principal.user_id)
    if cursor > access.last_event_sequence:
        # After event cleanup the floor is last_event_sequence + 1; that exact
        # cursor is a valid "all history purged" position, not an invalid ID.
        if not (access.event_history_floor > 0 and cursor == access.event_history_floor):
            raise InvalidRequestError("Last-Event-ID is out of range")

    acquired = manager.acquire(principal.user_id)
    if acquired is AcquireResult.LIMIT:
        raise RateLimitedError("Too many concurrent SSE connections")
    if acquired is AcquireResult.GLOBAL_LIMIT:
        raise ServiceUnavailableError("SSE connection capacity is temporarily unavailable")
    if acquired is AcquireResult.SHUTDOWN:
        raise ServiceUnavailableError("Server is shutting down")
    lease = manager.lease(principal.user_id)

    service = SSEStreamService(
        query=query,
        poll_interval_seconds=settings.sse_poll_interval_seconds,
        heartbeat_interval_seconds=settings.sse_heartbeat_interval_seconds,
        access_recheck_seconds=settings.sse_access_recheck_seconds,
        max_connection_seconds=settings.sse_max_connection_seconds,
        batch_size=settings.sse_event_batch_size,
        retry_milliseconds=settings.sse_retry_milliseconds,
        db_error_retries=settings.sse_db_error_retries,
    )
    deadline, deadline_reason = service.connection_deadline(principal)

    async def body() -> AsyncIterator[str]:
        try:
            async for chunk in service.stream(
                run_id=run_id,
                principal=principal,
                last_event_id=cursor,
                shutdown=manager.shutdown_event,
                deadline=deadline,
                deadline_reason=deadline_reason,
                history_floor=access.event_history_floor,
            ):
                yield chunk
        finally:
            lease.release()

    try:
        response = SSEResponse(
            body(),
            lease=lease,
            deadline=deadline,
            shutdown_event=manager.shutdown_event,
            send_timeout_seconds=settings.sse_send_timeout_seconds,
            # 停机注释宽限不超过一个轮询周期；生成器会因 shutdown 事件立即
            # 唤醒，提前完成时 asyncio.wait 会立即返回，不追加固定延迟。
            shutdown_grace_seconds=settings.sse_poll_interval_seconds,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    except Exception:
        # 响应构造失败不得泄漏连接配额。
        lease.release()
        raise
    return response


def _tool_history_status(run: Any) -> str:
    if run.tool_logs_cleared_at is None:
        return "available"
    if run.tool_logs_cleared_count > 0 and run.tool_logs_retained_count > 0:
        return "partial"
    if run.tool_logs_cleared_count > 0:
        return "cleared"
    if run.tool_logs_retained_count > 0:
        return "retained"
    return "available"


def _step_out(step: ExecutionStep) -> ExecutionStepOut:
    return ExecutionStepOut(
        id=step.id,
        logical_id=step.logical_id,
        plan_version=step.plan_version,
        step_index=step.step_index,
        step_type=step.step_type,
        name=step.name,
        description=step.description,
        status=step.status,
        attempt_count=step.attempt_count,
        error_message=public_error_message(step.error_message),
        started_at=step.started_at,
        completed_at=step.completed_at,
    )


def _tool_call_out(call: ToolCall) -> ToolCallOut:
    return ToolCallOut(
        id=call.id,
        tool_name=call.tool_name,
        tool_version=call.tool_version,
        logical_call_id=call.logical_call_id,
        status=call.status,
        risk_level=call.risk_level,
        requires_approval=call.requires_approval,
        retry_count=call.retry_count,
        input=public_tool_input(call.tool_name, call.input_params),
        started_at=call.started_at,
        completed_at=call.completed_at,
    )


def _tool_result_out(result: ToolResult, tool_name: str) -> ToolResultOut:
    return ToolResultOut(
        id=result.id,
        tool_call_id=result.tool_call_id,
        attempt_number=result.attempt_number,
        outcome=result.outcome,
        output=public_tool_output(tool_name, result.output_data),
        error_type=public_error_message(result.error_type),
        error_message=public_error_message(result.error_message),
        execution_time_ms=result.execution_time_ms,
        created_at=result.created_at,
    )


__all__ = ["router"]
