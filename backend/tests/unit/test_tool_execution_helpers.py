"""工具执行层的输出边界与错误截断测试。"""

from __future__ import annotations

from app.services.tool_execution import MAX_OUTPUT_BYTES, _bounded_output, _truncate_error


def test_none_output_stays_none() -> None:
    assert _bounded_output(None) is None


def test_small_output_is_unchanged() -> None:
    data = {"value": 5187, "expression": "(128*36)+579"}
    assert _bounded_output(data) == data


def test_large_output_is_replaced_by_truncation_marker() -> None:
    data = {"blob": "x" * (MAX_OUTPUT_BYTES + 10)}
    result = _bounded_output(data)
    assert result is not None
    assert result["truncated"] is True
    assert result["original_bytes"] > MAX_OUTPUT_BYTES


def test_circular_output_is_marked_unserializable() -> None:
    data: dict[str, object] = {}
    data["self"] = data
    result = _bounded_output(data)
    assert result == {"truncated": True, "reason": "unserializable_output"}


def test_error_message_is_truncated_to_four_kib() -> None:
    truncated = _truncate_error("e" * 10_000)
    assert truncated is not None
    assert len(truncated) == 4096
    assert _truncate_error(None) is None
