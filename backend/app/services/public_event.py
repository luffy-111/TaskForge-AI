"""公开事件白名单与严格投影（Batch 04-B）。

事实来源只有 PostgreSQL ``task_events``。本模块是应用层投影过滤器：只放行
显式白名单内的数据库事件类型，并用 ``app.schemas.event`` 中的字段模型重建
载荷。未知/内部事件返回 ``None`` —— 采用白名单而不是“屏蔽已知敏感项”。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import BaseModel

from app.schemas.event import (
    ApprovalApprovedData,
    ApprovalRejectedData,
    ApprovalRequestedData,
    PlanCreatedData,
    PlanUpdatedData,
    PublicEventType,
    StepCompletedData,
    StepFailedData,
    StepStartedData,
    StreamErrorData,
    TaskCancelledData,
    TaskCompletedData,
    TaskFailedData,
    TaskStartedData,
    ToolCallCompletedData,
    ToolCallFailedData,
    ToolCallStartedData,
)
from app.schemas.run import RunTokenUsage
from app.services.public_view import (
    MAX_PUBLIC_STRING_CHARS,
    public_error_message,
    public_final_answer,
    public_token_usage,
    public_tool_error_type,
)

# 数据库事件类型 -> 公开 SSE 事件名。未列出的类型一律不公开。
PUBLIC_EVENT_TYPES: Mapping[str, PublicEventType] = {
    "run_started": PublicEventType.TASK_STARTED,
    "plan_created": PublicEventType.PLAN_CREATED,
    "plan_updated": PublicEventType.PLAN_UPDATED,
    "step_started": PublicEventType.STEP_STARTED,
    "step_completed": PublicEventType.STEP_COMPLETED,
    "step_failed": PublicEventType.STEP_FAILED,
    "tool_call_started": PublicEventType.TOOL_CALL_STARTED,
    "tool_call_completed": PublicEventType.TOOL_CALL_COMPLETED,
    "tool_call_failed": PublicEventType.TOOL_CALL_FAILED,
    "approval_requested": PublicEventType.APPROVAL_REQUESTED,
    "approval_approved": PublicEventType.APPROVAL_APPROVED,
    "approval_rejected": PublicEventType.APPROVAL_REJECTED,
    "run_completed": PublicEventType.TASK_COMPLETED,
    "run_failed": PublicEventType.TASK_FAILED,
    "run_cancelled": PublicEventType.TASK_CANCELLED,
    "error_occurred": PublicEventType.ERROR,
}

# 终态数据库事件。损坏的终态事件不能静默跳过，也不能伪造成功。
TERMINAL_DB_EVENTS: frozenset[str] = frozenset({"run_completed", "run_failed", "run_cancelled"})

TERMINAL_PUBLIC_EVENTS: frozenset[PublicEventType] = frozenset(
    {
        PublicEventType.TASK_COMPLETED,
        PublicEventType.TASK_FAILED,
        PublicEventType.TASK_CANCELLED,
    }
)

# 只允许出现在公开载荷中的安全业务错误分类。
_SAFE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "budget_exhausted",
        "cancelled",
        "deadline_exceeded",
        "execution_blocked",
        "execution_failed",
        "execution_timeout",
        "failed",
        "incomplete",
        "invalid_output",
        "invalid_plan",
        "planning_failed",
        "replan_exhausted",
        "tool_failed",
        "verification_failed",
    }
)

# 终态失败只公开稳定、面向用户的提示。原始 failure_reason 可能包含异常类型、
# SQL/数据库地址、Provider 响应或其他内部诊断，仅保存在数据库中供运维排查，
# 绝不进入公开事件流。
_PUBLIC_FAILURE_MESSAGES: Mapping[str, str] = {
    "budget_exhausted": "The execution budget was exhausted",
    "cancelled": "The execution was cancelled",
    "deadline_exceeded": "The execution deadline was exceeded",
    "execution_blocked": "Execution was blocked",
    "execution_timeout": "Execution timed out",
    "failed": "Execution failed",
    "incomplete": "Execution did not complete",
    "invalid_output": "The execution produced invalid output",
    "invalid_plan": "The execution plan was invalid",
    "planning_failed": "Planning failed",
    "replan_exhausted": "The replanning limit was reached",
    "tool_failed": "A tool call failed",
    "verification_failed": "Task verification did not pass",
}
_DEFAULT_FAILURE_MESSAGE = "Execution failed"


@dataclass(frozen=True)
class EventRow:
    """从 ``task_events`` 读取的最小事实，不携带内部来源或原始对象。"""

    sequence_number: int
    event_type: str
    event_data: Mapping[str, object] | None
    task_id: uuid.UUID
    run_id: uuid.UUID
    created_at: datetime


@dataclass(frozen=True)
class EventEnrichment:
    """同一批次内一次性批量取得的公开补充信息（无 N+1）。"""

    step_names: Mapping[uuid.UUID, str] = field(default_factory=dict)
    # key = (logical_call_id, attempt_number) -> 已按工具白名单投影的结果
    tool_results: Mapping[tuple[str, int], dict[str, object]] = field(default_factory=dict)


@dataclass(frozen=True)
class PublicEvent:
    sequence_number: int
    event_type: PublicEventType
    data: dict[str, object]
    terminal: bool


def _data(row: EventRow) -> Mapping[str, object]:
    value = row.event_data
    return value if isinstance(value, dict) else {}


def _text(data: Mapping[str, object], key: str) -> str | None:
    value = data.get(key)
    if not isinstance(value, str):
        return None
    text = value.replace("\x00", "").strip()
    if not text:
        return None
    return text[:MAX_PUBLIC_STRING_CHARS]


def _integer(data: Mapping[str, object], key: str) -> int | None:
    value = data.get(key)
    # bool 是 int 的子类；事件序号/计数不应接受布尔值。
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _uuid(data: Mapping[str, object], key: str) -> uuid.UUID | None:
    value = data.get(key)
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _safe_code(value: object, *, default: str) -> str:
    text = public_error_message(value)
    if text is None:
        return default
    code = text.lower().replace(" ", "_")
    if code in _SAFE_ERROR_CODES:
        return code
    return default


def _project(row: EventRow, enrichment: EventEnrichment) -> PublicEvent | None:
    mapped = PUBLIC_EVENT_TYPES.get(row.event_type)
    if mapped is None:
        # 未知 / 内部事件：默认拒绝公开。
        return None
    data = _data(row)
    payload: BaseModel
    match row.event_type:
        case "run_started":
            task_id = _uuid(data, "task_id")
            if task_id is None:
                return None
            payload = TaskStartedData(
                task_id=task_id,
                run_id=row.run_id,
                started_at=row.created_at,
            )
        case "plan_created":
            plan_version = _integer(data, "plan_version")
            step_count = _integer(data, "step_count")
            if plan_version is None or step_count is None:
                return None
            payload = PlanCreatedData(plan_version=plan_version, step_count=step_count)
        case "plan_updated":
            plan_version = _integer(data, "plan_version")
            step_count = _integer(data, "step_count")
            if plan_version is None or step_count is None:
                return None
            payload = PlanUpdatedData(
                plan_version=plan_version,
                previous_version=_integer(data, "previous_version"),
                step_count=step_count,
            )
        case "step_started":
            step_id = _uuid(data, "step_id")
            logical_id = _text(data, "logical_id")
            attempt_count = _integer(data, "attempt_count")
            if step_id is None or logical_id is None or attempt_count is None:
                return None
            payload = StepStartedData(
                step_id=step_id,
                logical_id=logical_id,
                plan_version=_integer(data, "plan_version"),
                attempt_count=attempt_count,
                name=enrichment.step_names.get(step_id),
            )
        case "step_completed":
            step_id = _uuid(data, "step_id")
            logical_id = _text(data, "logical_id")
            attempt_count = _integer(data, "attempt_count")
            if step_id is None or logical_id is None or attempt_count is None:
                return None
            payload = StepCompletedData(
                step_id=step_id,
                logical_id=logical_id,
                attempt_count=attempt_count,
                name=enrichment.step_names.get(step_id),
            )
        case "step_failed":
            step_id = _uuid(data, "step_id")
            logical_id = _text(data, "logical_id")
            attempt_count = _integer(data, "attempt_count")
            if step_id is None or logical_id is None or attempt_count is None:
                return None
            payload = StepFailedData(
                step_id=step_id,
                logical_id=logical_id,
                attempt_count=attempt_count,
                name=enrichment.step_names.get(step_id),
                error_message=public_error_message(data.get("error_message")),
            )
        case "tool_call_started":
            tool_name = _text(data, "tool_name")
            logical_call_id = _text(data, "logical_call_id")
            attempt_number = _integer(data, "attempt_number")
            if tool_name is None or logical_call_id is None or attempt_number is None:
                return None
            payload = ToolCallStartedData(
                tool_name=tool_name,
                logical_call_id=logical_call_id,
                attempt_number=attempt_number,
            )
        case "tool_call_completed":
            tool_name = _text(data, "tool_name")
            logical_call_id = _text(data, "logical_call_id")
            attempt_number = _integer(data, "attempt_number")
            if tool_name is None or logical_call_id is None or attempt_number is None:
                return None
            payload = ToolCallCompletedData(
                tool_name=tool_name,
                logical_call_id=logical_call_id,
                attempt_number=attempt_number,
                duration_ms=_integer(data, "execution_time_ms"),
                result=enrichment.tool_results.get((logical_call_id, attempt_number)),
            )
        case "tool_call_failed":
            tool_name = _text(data, "tool_name")
            logical_call_id = _text(data, "logical_call_id")
            attempt_number = _integer(data, "attempt_number")
            if tool_name is None or logical_call_id is None or attempt_number is None:
                return None
            payload = ToolCallFailedData(
                tool_name=tool_name,
                logical_call_id=logical_call_id,
                attempt_number=attempt_number,
                error_type=public_tool_error_type(data.get("error_type")),
            )
        case "approval_requested":
            approval_id = _uuid(data, "approval_id")
            if approval_id is None:
                return None
            payload = ApprovalRequestedData(
                approval_id=approval_id,
                tool_name=_text(data, "tool_name"),
                risk_level=_text(data, "risk_level"),
            )
        case "approval_approved":
            approval_id = _uuid(data, "approval_id")
            if approval_id is None:
                return None
            payload = ApprovalApprovedData(approval_id=approval_id)
        case "approval_rejected":
            approval_id = _uuid(data, "approval_id")
            if approval_id is None:
                return None
            payload = ApprovalRejectedData(
                approval_id=approval_id,
                reason=public_error_message(data.get("reason")),
            )
        case "run_completed":
            final_answer = public_final_answer(data.get("final_answer_preview"))
            if final_answer is None:
                # 缺失/空/非法的终态回答属于损坏的公开终态：由查询层标记为
                # InvalidPublicEvent，绝不能退化为空答案的 task_completed。
                return None
            usage = public_token_usage(data.get("token_usage"))
            payload = TaskCompletedData(
                final_answer=final_answer,
                usage=RunTokenUsage.model_validate(usage) if usage is not None else None,
            )
        case "run_failed":
            error_type = _safe_code(data.get("stage_outcome"), default="execution_failed")
            payload = TaskFailedData(
                error_type=error_type,
                error_message=_PUBLIC_FAILURE_MESSAGES.get(error_type, _DEFAULT_FAILURE_MESSAGE),
            )
        case "run_cancelled":
            payload = TaskCancelledData(
                reason=public_error_message(data.get("reason")) or "cancelled"
            )
        case "error_occurred":
            payload = StreamErrorData(
                error_type=_safe_code(data.get("error_type"), default="execution_failed"),
                message=public_error_message(data.get("message")) or "Execution error",
            )
        case _:  # pragma: no cover - 上面的白名单已穷尽映射；防御性默认拒绝
            return None

    return PublicEvent(
        sequence_number=row.sequence_number,
        event_type=mapped,
        data=payload.model_dump(mode="json"),
        terminal=mapped in TERMINAL_PUBLIC_EVENTS,
    )


def project_event(row: EventRow, enrichment: EventEnrichment) -> PublicEvent | None:
    """投影单条持久化事件；内部/未知事件返回 ``None``。"""
    return _project(row, enrichment)


def is_known_public_event(event_type: str) -> bool:
    """是否为已批准公开的数据库事件类型（载荷可能仍损坏）。"""
    return event_type in PUBLIC_EVENT_TYPES


def is_terminal_db_event(event_type: str) -> bool:
    return event_type in TERMINAL_DB_EVENTS


__all__ = [
    "EventEnrichment",
    "EventRow",
    "PUBLIC_EVENT_TYPES",
    "PublicEvent",
    "TERMINAL_DB_EVENTS",
    "TERMINAL_PUBLIC_EVENTS",
    "is_known_public_event",
    "is_terminal_db_event",
    "project_event",
]
