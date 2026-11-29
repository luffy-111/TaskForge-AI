"""公开事件白名单、严格投影与 SSE 线格式单元验收（Batch 04-B）。"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest

from app.schemas.event import PublicEventType
from app.services.public_event import (
    EventEnrichment,
    EventRow,
    PublicEvent,
    project_event,
)
from app.services.sse import HEARTBEAT_FRAME, format_event, stream_error_frame

RUN_ID = uuid.uuid4()
TASK_ID = uuid.uuid4()
CREATED = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)

_INTERNAL_TYPES = (
    "budget_initialized",
    "llm_attempt_reserved",
    "llm_attempt_confirmed",
    "replan_started",
    "verification_completed",
    "assistant_message_created",
    "run_resumed",
    "step_skipped",
    "tool_call_uncertain",
    "plan_validated",
    "memory_retrieved",
    "memory_stored",
    "some_future_internal_event",
)


def _row(event_type: str, data: dict[str, object] | None = None, seq: int = 1) -> EventRow:
    return EventRow(
        sequence_number=seq,
        event_type=event_type,
        event_data=data,
        task_id=TASK_ID,
        run_id=RUN_ID,
        created_at=CREATED,
    )


@pytest.mark.parametrize("event_type", _INTERNAL_TYPES)
def test_internal_and_unknown_events_are_never_public(event_type: str) -> None:
    row = _row(event_type, {"secret": "provider-key", "execution_owner": "worker-1"})
    assert project_event(row, EventEnrichment()) is None


def test_run_started_projects_only_whitelisted_fields() -> None:
    row = _row(
        "run_started",
        {"task_id": str(TASK_ID), "internal_owner": "worker", "lease_generation": 7},
        seq=3,
    )
    event = project_event(row, EventEnrichment())
    assert event is not None
    assert event.sequence_number == 3
    assert event.event_type is PublicEventType.TASK_STARTED
    assert event.data["task_id"] == str(TASK_ID)
    assert event.data["run_id"] == str(RUN_ID)
    assert str(event.data["started_at"]).replace("Z", "+00:00") == CREATED.isoformat()
    assert set(event.data) == {"task_id", "run_id", "started_at"}


def test_plan_and_step_events_are_summaries_not_raw_prompts() -> None:
    plan = project_event(
        _row(
            "plan_created",
            {
                "plan_version": 1,
                "step_count": 2,
                "acceptance_criteria": "SYSTEM PROMPT INTERNAL",
            },
            seq=1,
        ),
        EventEnrichment(),
    )
    assert plan is not None
    assert plan.data == {"plan_version": 1, "step_count": 2}
    assert "SYSTEM PROMPT" not in json.dumps(plan.data)

    step_id = uuid.uuid4()
    step = project_event(
        _row(
            "step_started",
            {
                "step_id": str(step_id),
                "logical_id": "step_1",
                "plan_version": 1,
                "attempt_count": 0,
                "prompt": "hidden chain of thought",
            },
            seq=2,
        ),
        EventEnrichment(step_names={step_id: "读取数据"}),
    )
    assert step is not None
    assert step.data["name"] == "读取数据"
    assert "prompt" not in step.data


def test_tool_completed_uses_sanitized_batch_enrichment() -> None:
    row = _row(
        "tool_call_completed",
        {
            "tool_name": "calculator",
            "logical_call_id": "calc-1",
            "attempt_number": 1,
            "execution_time_ms": 4,
            "error_type": None,
            "internal_raw_response": {"headers": "secret"},
        },
        seq=5,
    )
    enrichment = EventEnrichment(
        tool_results={
            ("calc-1", 1): {
                "expression": "1+1",
                "value": 2,
                "value_type": "int",
                "display": "2",
            }
        }
    )
    event = project_event(row, enrichment)
    assert event is not None
    assert event.event_type is PublicEventType.TOOL_CALL_COMPLETED
    assert event.data["result"] == {
        "expression": "1+1",
        "value": 2,
        "value_type": "int",
        "display": "2",
    }
    assert "internal_raw_response" not in event.data


def test_tool_failed_hides_internal_lease_error_code() -> None:
    event = project_event(
        _row(
            "tool_call_failed",
            {
                "tool_name": "calculator",
                "logical_call_id": "calc-9",
                "attempt_number": 2,
                "error_type": "lease_taken_over",
            },
        ),
        EventEnrichment(),
    )
    assert event is not None
    assert event.data["error_type"] == "tool_error"


def test_terminal_completed_projects_answer_and_usage_only() -> None:
    usage = {
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
        "usage_reported": True,
        "calls_with_usage": 1,
        "calls_without_usage": 0,
    }
    event = project_event(
        _row(
            "run_completed",
            {
                "task_id": str(TASK_ID),
                "plan_version": 1,
                "input_fingerprint": "fingerprint-secret",
                "final_answer_preview": "最终答案",
                "token_usage": usage,
            },
        ),
        EventEnrichment(),
    )
    assert event is not None
    assert event.terminal is True
    assert event.event_type is PublicEventType.TASK_COMPLETED
    assert event.data["final_answer"] == "最终答案"
    assert event.data["usage"] == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }
    assert "fingerprint" not in json.dumps(event.data)


def test_terminal_failed_uses_stable_sanitized_message() -> None:
    event = project_event(
        _row(
            "run_failed",
            {
                "task_id": str(TASK_ID),
                "stage_outcome": "verification_failed",
                "failure_reason": "OperationalError: password authentication failed at db.internal:5432",
                "failure_reason_preview": "OperationalError: password authentication failed at db.internal:5432",
            },
        ),
        EventEnrichment(),
    )
    assert event is not None
    assert event.terminal is True
    assert event.event_type is PublicEventType.TASK_FAILED
    assert event.data == {
        "error_type": "verification_failed",
        "error_message": "Task verification did not pass",
    }


@pytest.mark.parametrize(
    ("stage_outcome", "expected"),
    [
        ("verification_failed", "Task verification did not pass"),
        ("invalid_plan", "The execution plan was invalid"),
        ("replan_exhausted", "The replanning limit was reached"),
        ("budget_exhausted", "The execution budget was exhausted"),
        ("deadline_exceeded", "The execution deadline was exceeded"),
        ("execution_blocked", "Execution was blocked"),
        ("incomplete", "Execution did not complete"),
        (None, "Execution failed"),
    ],
)
def test_terminal_failed_maps_stage_to_fixed_message(
    stage_outcome: str | None, expected: str
) -> None:
    marker = "FICTIONAL_SECRET_MARKER_F2"
    data: dict[str, object] = {"task_id": str(TASK_ID)}
    if stage_outcome is not None:
        data["stage_outcome"] = stage_outcome
    data["failure_reason"] = (
        f"RuntimeError: {marker} sql=SELECT * FROM users host=10.0.0.9 port=5432"
    )
    event = project_event(_row("run_failed", data), EventEnrichment())
    assert event is not None
    assert event.data["error_message"] == expected
    serialized = json.dumps(event.data)
    assert marker not in serialized
    assert "SELECT" not in serialized
    assert "5432" not in serialized


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"final_answer_preview": None},
        {"final_answer_preview": ""},
        {"final_answer_preview": "   "},
        {"final_answer_preview": 123},
        {"final_answer_preview": {"answer": "nested"}},
    ],
)
def test_terminal_completed_without_valid_preview_is_not_public(
    payload: dict[str, object],
) -> None:
    """损坏的成功终态必须由 InvalidPublicEvent 处理，绝不能变成空答案成功。"""
    assert project_event(_row("run_completed", payload), EventEnrichment()) is None


def test_format_event_preserves_utf8_and_escapes_injection() -> None:
    event = PublicEvent(
        sequence_number=12,
        event_type=PublicEventType.STEP_STARTED,
        data={
            "step_id": str(uuid.uuid4()),
            "logical_id": "步骤",
            "attempt_count": 0,
            "name": "第一行\nevent: hacked\ndata: injected",
        },
        terminal=False,
    )
    frame = format_event(event)
    assert frame.startswith("id: 12\nevent: step_started\ndata: {")
    assert frame.endswith("\n\n")
    # JSON 转义后只能有一个 data 行，用户文本不能注入新的 SSE 字段。
    assert frame.count("\nevent:") == 1
    assert frame.count("\ndata:") == 1
    data_line = next(line for line in frame.splitlines() if line.startswith("data: "))
    decoded = json.loads(data_line[len("data: ") :])
    assert decoded["name"] == "第一行\nevent: hacked\ndata: injected"
    assert "步骤" in frame


def test_heartbeat_and_error_frames_do_not_change_event_id() -> None:
    assert HEARTBEAT_FRAME == ": heartbeat\n\n"
    assert "id:" not in HEARTBEAT_FRAME
    assert "event:" not in HEARTBEAT_FRAME
    error = stream_error_frame("stream_unavailable", "Event stream temporarily unavailable")
    assert error.startswith("event: error\ndata: ")
    assert "id:" not in error


def test_missing_required_fields_are_dropped_not_fabricated() -> None:
    assert project_event(_row("approval_approved", {}), EventEnrichment()) is None
    assert project_event(_row("step_started", {"logical_id": "x"}), EventEnrichment()) is None
