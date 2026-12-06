"""任务接口（API.md 第四章）。创建任务不代表 Agent 已启动。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db, get_settings
from app.core.config import Settings
from app.core.pagination import paginated
from app.core.responses import success
from app.models.user import User
from app.schemas.task import TaskCancelled, TaskCreate, TaskCreated, TaskDetail, TaskListItem
from app.services.task import TaskService

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.post("", status_code=201)
async def create_task(
    payload: TaskCreate,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=255),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    service = TaskService(db, current_user.id, settings)
    key = idempotency_key.strip() if idempotency_key and idempotency_key.strip() else None
    task, _created = await service.create(payload, key)
    body = TaskCreated.model_validate(task).model_dump(mode="json")
    return JSONResponse(status_code=201, content=success(body))


@router.get("")
async def list_tasks(
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = TaskService(db, current_user.id)
    items, total = await service.list_page(status=status, page=page, page_size=page_size)
    data = paginated(
        [TaskListItem.model_validate(item).model_dump(mode="json") for item in items],
        total,
        page,
        page_size,
    )
    return JSONResponse(status_code=200, content=success(data))


@router.get("/{task_id}")
async def get_task(
    task_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = TaskService(db, current_user.id)
    task = await service.get(task_id)
    body = TaskDetail.model_validate(task).model_dump(mode="json")
    return JSONResponse(status_code=200, content=success(body))


@router.delete("/{task_id}", status_code=204)
async def delete_task(
    task_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await TaskService(db, current_user.id).delete(task_id)
    return Response(status_code=204)


@router.post("/{task_id}/cancel")
async def cancel_task(
    task_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = TaskService(db, current_user.id)
    task = await service.cancel(task_id)
    # Local cancellation is only an optimization after the DB commit; the
    # coordinator may still be in the middle of a fenced write.
    coordinator = getattr(request.app.state, "coordinator", None)
    if coordinator is not None and service.last_cancelled_run_id is not None:
        coordinator.cancel_local(service.last_cancelled_run_id)
    body = TaskCancelled.model_validate(task).model_dump(mode="json")
    return JSONResponse(status_code=200, content=success(body))
