"""审批公开响应模型（Batch 04-A）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ApprovalStatus = Literal["pending", "approved", "rejected", "expired"]
ApprovalDecisionStatus = Literal["approved", "rejected"]
RiskLevel = Literal["low", "medium", "high", "critical"]


class ApprovalListItem(BaseModel):
    id: uuid.UUID
    task_id: uuid.UUID
    title: str
    description: str | None
    risk_level: RiskLevel
    request_data: dict[str, object]
    status: ApprovalStatus
    expires_at: datetime
    created_at: datetime


class ApprovalDetail(ApprovalListItem):
    decided_at: datetime | None
    decision_reason: str | None


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=2000)


class ApprovalDecisionOut(BaseModel):
    id: uuid.UUID
    status: ApprovalDecisionStatus
    decided_at: datetime


__all__ = [
    "ApprovalDecisionOut",
    "ApprovalDetail",
    "ApprovalDecisionRequest",
    "ApprovalDecisionStatus",
    "ApprovalListItem",
    "ApprovalStatus",
    "RiskLevel",
]
