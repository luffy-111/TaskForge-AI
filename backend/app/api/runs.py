"""Run、执行步骤与工具审计只读接口（Batch 04-A）。"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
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
from app.services.public_view import (
    public_error_message,
    public_token_usage,
    public_tool_input,
    public_tool_output,
)
from app.services.run_query import RunQueryService

router = APIRouter(tags=["runs"])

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
