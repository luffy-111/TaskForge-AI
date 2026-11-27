"""Current Time 工具的时区、Clock 注入与输出格式测试。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from app.tools.current_time import CurrentTimeTool
from app.tools.exceptions import ToolValidationError
from app.tools.schemas import ToolContext, ToolResult

CTX = ToolContext(
    task_id="task",
    run_id="run",
    user_id="user",
    step_logical_id="step_1",
)
FIXED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _clock(*values: datetime) -> Callable[[], datetime]:
    iterator = iter(values)

    def _next() -> datetime:
        return next(iterator)

    return _next


async def _call(tool: CurrentTimeTool, timezone: str = "UTC") -> ToolResult:
    params = tool.validate_params({"timezone": timezone})
    return await tool.execute(params, CTX)


async def test_default_is_utc_with_explicit_offset() -> None:
    tool = CurrentTimeTool(clock=lambda: FIXED)
    result = await _call(tool)
    assert result.outcome == "succeeded"
    assert result.data is not None
    assert result.data["timezone"] == "UTC"
    assert result.data["iso8601"] == "2026-01-02T03:04:05+00:00"
    assert result.data["utc_iso8601"] == "2026-01-02T03:04:05+00:00"
    assert result.data["utc_offset_seconds"] == 0


async def test_asia_shanghai_conversion() -> None:
    tool = CurrentTimeTool(clock=lambda: FIXED)
    result = await _call(tool, "Asia/Shanghai")
    assert result.data is not None
    assert result.data["iso8601"] == "2026-01-02T11:04:05+08:00"
    assert result.data["utc_offset_seconds"] == 8 * 3600
    parsed = datetime.fromisoformat(result.data["iso8601"])
    assert parsed.utcoffset() is not None


async def test_america_new_york_winter_offset() -> None:
    tool = CurrentTimeTool(clock=lambda: FIXED)
    result = await _call(tool, "America/New_York")
    assert result.data is not None
    assert result.data["iso8601"] == "2026-01-01T22:04:05-05:00"
    assert result.data["utc_offset_seconds"] == -5 * 3600


async def test_invalid_timezone_is_a_structured_failure() -> None:
    tool = CurrentTimeTool(clock=lambda: FIXED)
    result = await _call(tool, "Mars/Olympus")
    assert result.outcome == "failed"
    assert result.error_type == "invalid_timezone"


async def test_naive_clock_is_interpreted_as_utc() -> None:
    tool = CurrentTimeTool(clock=lambda: datetime(2026, 1, 2, 3, 4, 5))
    result = await _call(tool)
    assert result.data is not None
    assert result.data["iso8601"] == "2026-01-02T03:04:05+00:00"


async def test_clock_is_invoked_per_execution_not_cached_by_tool() -> None:
    second = datetime(2026, 1, 2, 4, 0, 0, tzinfo=UTC)
    tool = CurrentTimeTool(clock=_clock(FIXED, second))
    first = await _call(tool)
    later = await _call(tool)
    assert first.data is not None and later.data is not None
    assert first.data["iso8601"] != later.data["iso8601"]


def test_timezone_parameter_is_strict() -> None:
    tool = CurrentTimeTool(clock=lambda: FIXED)
    with pytest.raises(ToolValidationError):
        tool.validate_params({"timezone": ""})
    with pytest.raises(ToolValidationError):
        tool.validate_params({"timezone": "../../etc/passwd"})
    with pytest.raises(ToolValidationError):
        tool.validate_params({"timezone": "UTC", "extra": 1})


def test_definition_declares_safe_repeat_semantics() -> None:
    definition = CurrentTimeTool().definition
    assert definition.supports_idempotency is True
    assert definition.requires_approval is False
    assert definition.risk_level == "low"
