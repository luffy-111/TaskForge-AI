"""Run、执行步骤与工具审计的公开响应模型（Batch 04-A）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

RunStatus = Literal["pending", "running", "waiting_approval", "completed", "failed", "cancelled"]
StepStatus = Literal["pending", "running", "completed", "failed", "skipped"]
ToolCallStatus = Literal["pending", "running", "completed", "failed", "timeout", "uncertain"]
ToolOutcome = Literal["succeeded", "failed", "uncertain"]
ToolHistoryStatus = Literal["available", "partial", "cleared", "retained"]
RiskLevel = Literal["low", "medium", "high", "critical"]


class RunTokenUsage(BaseModel):
    """公开 Token 摘要；未知计数为 null，合法零保持 0。"""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


class RunListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_number: int
    status: RunStatus
    retry_count: int
    replan_count: int
    started_at: datetime | None
    completed_at: datetime | None


class RunDetail(RunListItem):
    task_id: uuid.UUID
    token_usage: RunTokenUsage | None
    tool_history_status: ToolHistoryStatus = "available"


class ExecutionStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    logical_id: str
    plan_version: int
    step_index: int
    step_type: str
    name: str
    description: str | None
    status: StepStatus
    attempt_count: int
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None


class ToolCallOut(BaseModel):
    id: uuid.UUID
    tool_name: str
    tool_version: str | None
    logical_call_id: str
    status: ToolCallStatus
    risk_level: RiskLevel
    requires_approval: bool
    retry_count: int
    input: dict[str, object]
    started_at: datetime | None
    completed_at: datetime | None


class ToolResultOut(BaseModel):
    id: uuid.UUID
    tool_call_id: uuid.UUID
    attempt_number: int
    outcome: ToolOutcome
    output: dict[str, object] | None
    error_type: str | None
    error_message: str | None
    execution_time_ms: int | None
    created_at: datetime


__all__ = [
    "ExecutionStepOut",
    "RiskLevel",
    "RunDetail",
    "RunListItem",
    "RunStatus",
    "RunTokenUsage",
    "StepStatus",
    "ToolCallOut",
    "ToolCallStatus",
    "ToolHistoryStatus",
    "ToolOutcome",
    "ToolResultOut",
]
