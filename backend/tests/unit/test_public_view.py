"""公开投影白名单与未知 Usage 语义单元测试。"""

from __future__ import annotations

import uuid

from app.services.message_bridge import final_message_id
from app.services.public_view import (
    public_approval_request_data,
    public_token_usage,
    public_tool_input,
    public_tool_output,
)


def test_tool_public_fields_use_explicit_allowlists() -> None:
    assert public_tool_input("calculator", {"expression": "1+1", "secret": "hidden"}) == {
        "expression": "1+1"
    }
    assert public_tool_input("unknown_tool", {"expression": "1+1"}) == {}
    assert public_tool_output("calculator", {"value": 2, "raw_response": {"secret": "hidden"}}) == {
        "value": 2
    }
    assert public_tool_output("unknown_tool", {"value": 2}) is None
    assert public_approval_request_data(
        tool_name="unknown_tool",
        logical_call_id="call-1",
        risk_level="high",
        input_params={"secret": "hidden"},
    ) == {
        "tool_name": "unknown_tool",
        "logical_call_id": "call-1",
        "risk_level": "high",
    }


def test_public_token_usage_never_fabricates_zero() -> None:
    assert public_token_usage(None) is None
    assert public_token_usage(
        {
            "usage_reported": False,
            "calls_with_usage": 0,
            "calls_without_usage": 1,
        }
    ) == {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}
    assert public_token_usage(
        {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "usage_reported": True,
            "calls_with_usage": 1,
            "calls_without_usage": 0,
        }
    ) == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    # 部分调用未上报时，已知计数只是下界，不得当作完整累计值公开。
    assert public_token_usage(
        {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "usage_reported": False,
            "calls_with_usage": 1,
            "calls_without_usage": 1,
        }
    ) == {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}


def test_final_message_id_is_deterministic_and_task_scoped() -> None:
    task_id = uuid.UUID("11111111-1111-4111-8111-111111111111")
    other = uuid.UUID("22222222-2222-4222-8222-222222222222")
    assert final_message_id(task_id) == final_message_id(task_id)
    assert final_message_id(task_id) != final_message_id(other)
    assert final_message_id(task_id) == uuid.uuid5(
        uuid.uuid5(uuid.NAMESPACE_URL, "taskforge:final-assistant-message:v1"),
        f"task:{task_id}",
    )
