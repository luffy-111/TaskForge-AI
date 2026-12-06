"""会话与消息接口（API.md 第三章）。"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.core.pagination import paginated
from app.core.responses import success
from app.models.user import User
from app.schemas.conversation import (
    ConversationCreate,
    ConversationCreated,
    ConversationDetail,
    ConversationListItem,
    MessageOut,
)
from app.services.conversation import ConversationService
from app.services.message import MessageService

router = APIRouter(prefix="/conversations", tags=["conversations"])


@router.get("")
async def list_conversations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = ConversationService(db, current_user.id)
    items, total = await service.list_page(page=page, page_size=page_size)
    data = paginated(
        [ConversationListItem.model_validate(item).model_dump(mode="json") for item in items],
        total,
        page,
        page_size,
    )
    return JSONResponse(status_code=200, content=success(data))


@router.post("", status_code=201)
async def create_conversation(
    payload: ConversationCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = ConversationService(db, current_user.id)
    conversation = await service.create(payload.title)
    body = ConversationCreated.model_validate(conversation).model_dump(mode="json")
    return JSONResponse(status_code=201, content=success(body))


@router.get("/{conversation_id}")
async def get_conversation(
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = ConversationService(db, current_user.id)
    conversation = await service.get(conversation_id)
    body = ConversationDetail.model_validate(conversation).model_dump(mode="json")
    return JSONResponse(status_code=200, content=success(body))


@router.delete("/{conversation_id}", status_code=204)
async def delete_conversation(
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await ConversationService(db, current_user.id).delete(conversation_id)
    return Response(status_code=204)


@router.get("/{conversation_id}/messages")
async def list_messages(
    conversation_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    before: datetime | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    service = MessageService(db, current_user.id)
    items, total = await service.list_messages(
        conversation_id=conversation_id,
        page=page,
        page_size=page_size,
        before=before,
    )
    data = paginated(
        [MessageOut.model_validate(item).model_dump(mode="json") for item in items],
        total,
        page,
        page_size,
    )
    return JSONResponse(status_code=200, content=success(data))
