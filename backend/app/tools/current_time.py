"""当前时间工具。

使用 ``zoneinfo`` 校验有效 IANA 时区，并通过可注入 Clock 保证测试确定性。
该工具没有外部写入副作用，但返回值并非恒定；``supports_idempotency=True``
表示可以安全重复调用，调用层对已持久化成功的逻辑调用仍必须复用原结果。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.tools.base import BaseTool
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult

Clock = Callable[[], datetime]


class CurrentTimeParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timezone: str = Field(default="UTC", min_length=1, max_length=100)

    @field_validator("timezone")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("timezone must not be blank")
        # 拒绝绝对路径与路径穿越，避免 zoneinfo 被诱导读取时区目录之外的文件。
        if stripped.startswith("/") or "\\" in stripped or ".." in stripped.split("/"):
            raise ValueError("timezone must be an IANA name, not a path")
        return stripped


class CurrentTimeTool(BaseTool):
    """返回指定 IANA 时区的当前时间（ISO 8601）。"""

    parameter_model = CurrentTimeParams

    def __init__(self, clock: Clock | None = None) -> None:
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        self._definition = ToolDefinition(
            name="get_current_time",
            description=(
                "Return the current time in a requested IANA timezone. "
                "The result always includes an explicit UTC offset."
            ),
            parameters_schema=CurrentTimeParams.model_json_schema(),
            returns_schema={
                "type": "object",
                "properties": {
                    "timezone": {"type": "string"},
                    "iso8601": {"type": "string"},
                    "utc_iso8601": {"type": "string"},
                    "utc_offset_seconds": {"type": "integer"},
                },
                "required": ["timezone", "iso8601", "utc_iso8601", "utc_offset_seconds"],
            },
            risk_level="low",
            timeout_seconds=2,
            supports_idempotency=True,
            requires_approval=False,
            has_external_side_effects=False,
            max_retries=3,
            version="1.0.0",
        )

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    async def execute(self, params: BaseModel, context: ToolContext) -> ToolResult:
        if not isinstance(params, CurrentTimeParams):
            raise TypeError("get_current_time 参数类型不正确")
        try:
            zone = ZoneInfo(params.timezone)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            return ToolResult(
                outcome="failed",
                error_type="invalid_timezone",
                error_message="timezone is not a valid IANA timezone",
            )

        now = self._clock()
        if not isinstance(now, datetime):
            raise TypeError("clock 必须返回 datetime")
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        utc_now = now.astimezone(UTC)
        local_now = utc_now.astimezone(zone)
        offset = local_now.utcoffset()
        if offset is None:
            return ToolResult(
                outcome="failed",
                error_type="invalid_timezone",
                error_message="timezone did not produce a UTC offset",
            )

        return ToolResult(
            outcome="succeeded",
            data={
                "timezone": zone.key,
                "iso8601": local_now.isoformat(),
                "utc_iso8601": utc_now.isoformat(),
                "utc_offset_seconds": int(offset.total_seconds()),
            },
        )
