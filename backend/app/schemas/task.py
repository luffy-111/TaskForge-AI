"""任务的请求/响应模型（API.md 第四章）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TaskStatus = Literal["pending", "running", "waiting_approval", "completed", "failed", "cancelled"]
CostStatus = Literal["unknown", "unpriced", "estimated", "actual"]


class TaskCreate(BaseModel):
    objective: str = Field(min_length=1, max_length=16000)
    conversation_id: uuid.UUID | None = None
    attachment_ids: list[uuid.UUID] = Field(default_factory=list)
    config: dict[str, object] | None = None

    @field_validator("objective")
    @classmethod
    def _objective_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("objective must not be blank")
        return value


class TaskCreated(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    objective: str
    status: TaskStatus
    created_at: datetime


class TaskListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    objective: str
    status: TaskStatus
    total_tokens: int
    created_at: datetime
    completed_at: datetime | None


class TaskDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    objective: str
    status: TaskStatus
    final_answer: str | None
    total_tokens: int
    total_cost: Decimal | None
    cost_status: CostStatus
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class TaskCancelled(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: TaskStatus
