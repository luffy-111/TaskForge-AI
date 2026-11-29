"""公开 SSE 事件类型与严格公开载荷模型（Batch 04-B）。

每个公开事件都使用显式字段模型构造，绝不复用 ``task_events.event_data``。
模型之外的字段无法进入公开流；未知或内部事件在投影层被丢弃。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel

from app.schemas.run import RunTokenUsage


class PublicEventType(StrEnum):
    """冻结的公开 SSE 事件名（API.md 5.4 / PHASE_02_DESIGN 18.3）。"""

    TASK_STARTED = "task_started"
    TASK_COMPLETED = "task_completed"
    TASK_FAILED = "task_failed"
    TASK_CANCELLED = "task_cancelled"
    STEP_STARTED = "step_started"
    STEP_COMPLETED = "step_completed"
    STEP_FAILED = "step_failed"
    TOOL_CALL_STARTED = "tool_call_started"
    TOOL_CALL_COMPLETED = "tool_call_completed"
    TOOL_CALL_FAILED = "tool_call_failed"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_APPROVED = "approval_approved"
    APPROVAL_REJECTED = "approval_rejected"
    PLAN_CREATED = "plan_created"
    PLAN_UPDATED = "plan_updated"
    ERROR = "error"


class TaskStartedData(BaseModel):
    task_id: uuid.UUID
    run_id: uuid.UUID
    started_at: datetime


class TaskCompletedData(BaseModel):
    final_answer: str
    usage: RunTokenUsage | None = None


class TaskFailedData(BaseModel):
    error_type: str
    error_message: str


class TaskCancelledData(BaseModel):
    reason: str


class PlanCreatedData(BaseModel):
    plan_version: int
    step_count: int


class PlanUpdatedData(BaseModel):
    plan_version: int
    previous_version: int | None = None
    step_count: int


class StepStartedData(BaseModel):
    step_id: uuid.UUID
    logical_id: str
    plan_version: int | None = None
    attempt_count: int
    name: str | None = None


class StepCompletedData(BaseModel):
    step_id: uuid.UUID
    logical_id: str
    attempt_count: int
    name: str | None = None


class StepFailedData(BaseModel):
    step_id: uuid.UUID
    logical_id: str
    attempt_count: int
    name: str | None = None
    error_message: str | None = None


class ToolCallStartedData(BaseModel):
    tool_name: str
    logical_call_id: str
    attempt_number: int


class ToolCallCompletedData(BaseModel):
    tool_name: str
    logical_call_id: str
    attempt_number: int
    duration_ms: int | None = None
    result: dict[str, object] | None = None


class ToolCallFailedData(BaseModel):
    tool_name: str
    logical_call_id: str
    attempt_number: int
    error_type: str | None = None


class ApprovalRequestedData(BaseModel):
    approval_id: uuid.UUID
    tool_name: str | None = None
    risk_level: str | None = None


class ApprovalApprovedData(BaseModel):
    approval_id: uuid.UUID


class ApprovalRejectedData(BaseModel):
    approval_id: uuid.UUID
    reason: str | None = None


class StreamErrorData(BaseModel):
    error_type: str
    message: str


__all__ = [
    "ApprovalApprovedData",
    "ApprovalRejectedData",
    "ApprovalRequestedData",
    "PlanCreatedData",
    "PlanUpdatedData",
    "PublicEventType",
    "StepCompletedData",
    "StepFailedData",
    "StepStartedData",
    "StreamErrorData",
    "TaskCancelledData",
    "TaskCompletedData",
    "TaskFailedData",
    "TaskStartedData",
    "ToolCallCompletedData",
    "ToolCallFailedData",
    "ToolCallStartedData",
]
