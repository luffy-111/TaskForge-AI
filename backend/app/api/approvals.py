"""审批查询与决策 HTTP 接口（Batch 04-A）。"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_current_user, get_db, get_session_factory, get_settings
from app.core.config import Settings
from app.core.exceptions import InvalidStateError
from app.core.responses import success
from app.models.user import User
from app.schemas.approval import (
    ApprovalDecisionOut,
    ApprovalDecisionRequest,
    ApprovalDetail,
    ApprovalListItem,
)
from app.schemas.common import ErrorEnvelope, PageData, SuccessEnvelope
from app.services.approval import ApprovalService
from app.services.approval_query import ApprovalQueryService
from app.services.execution_authorization import AccountExecutionBlockedError

router = APIRouter(prefix="/approvals", tags=["approvals"])

_LIST_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope, "description": "需要认证"},
    422: {"model": ErrorEnvelope, "description": "参数校验失败"},
}

_DETAIL_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope, "description": "需要认证"},
    404: {"model": ErrorEnvelope, "description": "资源不存在"},
    422: {"model": ErrorEnvelope, "description": "参数校验失败"},
}

_DECISION_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope, "description": "需要认证"},
    404: {"model": ErrorEnvelope, "description": "资源不存在"},
    409: {"model": ErrorEnvelope, "description": "审批状态不允许该操作"},
    422: {"model": ErrorEnvelope, "description": "参数校验失败"},
}


@router.get(
    "",
    response_model=SuccessEnvelope[PageData[ApprovalListItem]],
    responses=_LIST_ERRORS,
)
async def list_approvals(
    status: str = Query(default="pending"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = ApprovalQueryService(db, current_user.id)
    views, total = await service.list_page(status=status, page=page, page_size=page_size)
    data = PageData[ApprovalListItem](
        items=[
            ApprovalListItem(
                id=view.approval.id,
                task_id=view.approval.task_id,
                title=view.approval.title,
                description=view.approval.description,
                risk_level=view.approval.risk_level,
                request_data=view.request_data,
                status=view.approval.status,
                expires_at=view.approval.expires_at,
                created_at=view.approval.created_at,
            )
            for view in views
        ],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size if page_size else 0,
    )
    return JSONResponse(status_code=200, content=success(data.model_dump(mode="json")))


@router.get(
    "/{approval_id}",
    response_model=SuccessEnvelope[ApprovalDetail],
    responses=_DETAIL_ERRORS,
)
async def get_approval(
    approval_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    view = await ApprovalQueryService(db, current_user.id).get(approval_id)
    detail = ApprovalDetail(
        id=view.approval.id,
        task_id=view.approval.task_id,
        title=view.approval.title,
        description=view.approval.description,
        risk_level=view.approval.risk_level,
        request_data=view.request_data,
        status=view.approval.status,
        expires_at=view.approval.expires_at,
        created_at=view.approval.created_at,
        decided_at=view.approval.decided_at,
        decision_reason=view.approval.decision_reason,
    )
    return JSONResponse(status_code=200, content=success(detail.model_dump(mode="json")))


async def _decide(
    *,
    approval_id: uuid.UUID,
    decision: str,
    payload: ApprovalDecisionRequest | None,
    current_user: User,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> JSONResponse:
    service = ApprovalService(
        session_factory=session_factory,
        approval_ttl_seconds=settings.approval_ttl_seconds,
    )
    try:
        snapshot = await service.decide(
            approval_id,
            user_id=current_user.id,
            decision=decision,  # type: ignore[arg-type]
            reason=payload.reason if payload is not None else None,
        )
    except AccountExecutionBlockedError as exc:
        # A disable that commits after authentication but before the decision
        # must return a controlled conflict, never a 500.
        raise InvalidStateError("Account is disabled") from exc
    if snapshot.status == "expired":
        # Service 已提交过期状态，但 HTTP 请求没有授权任何工具执行；
        # 按 API.md 返回 409。
        raise InvalidStateError("Approval has expired")
    if snapshot.status not in ("approved", "rejected") or snapshot.decided_at is None:
        raise InvalidStateError("Approval decision was not persisted")
    body = ApprovalDecisionOut(
        id=snapshot.id,
        status=snapshot.status,
        decided_at=snapshot.decided_at,
    )
    return JSONResponse(status_code=200, content=success(body.model_dump(mode="json")))


@router.post(
    "/{approval_id}/approve",
    response_model=SuccessEnvelope[ApprovalDecisionOut],
    responses=_DECISION_ERRORS,
)
async def approve(
    approval_id: uuid.UUID,
    payload: ApprovalDecisionRequest | None = Body(default=None),
    current_user: User = Depends(get_current_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    return await _decide(
        approval_id=approval_id,
        decision="approved",
        payload=payload,
        current_user=current_user,
        session_factory=session_factory,
        settings=settings,
    )


@router.post(
    "/{approval_id}/reject",
    response_model=SuccessEnvelope[ApprovalDecisionOut],
    responses=_DECISION_ERRORS,
)
async def reject(
    approval_id: uuid.UUID,
    payload: ApprovalDecisionRequest | None = Body(default=None),
    current_user: User = Depends(get_current_user),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    return await _decide(
        approval_id=approval_id,
        decision="rejected",
        payload=payload,
        current_user=current_user,
        session_factory=session_factory,
        settings=settings,
    )


__all__ = ["router"]
