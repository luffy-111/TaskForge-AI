"""Run/Step/Tool/Approval 的公开投影辅助函数。

只暴露按工具显式声明的字段白名单；未知工具绝不返回原始参数或输出。
这是字段白名单，不是仅靠关键词的字符串脱敏。
"""

from __future__ import annotations

PUBLIC_TOOL_INPUT_KEYS: dict[str, tuple[str, ...]] = {
    "calculator": ("expression",),
    "get_current_time": ("timezone",),
}
PUBLIC_TOOL_OUTPUT_KEYS: dict[str, tuple[str, ...]] = {
    "calculator": ("expression", "value", "value_type", "display", "precision"),
    "get_current_time": ("timezone", "iso8601", "utc_iso8601", "utc_offset_seconds"),
}
MAX_PUBLIC_STRING_CHARS = 1000
MAX_PUBLIC_ERROR_CHARS = 500


def _scalar(value: object) -> object | None:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        text = value.replace("\x00", "")
        return text[:MAX_PUBLIC_STRING_CHARS]
    return None


def public_tool_input(tool_name: str, params: object) -> dict[str, object]:
    """只返回已知工具的白名单输入字段。"""
    if not isinstance(params, dict):
        return {}
    result: dict[str, object] = {}
    for key in PUBLIC_TOOL_INPUT_KEYS.get(tool_name, ()):
        if key not in params:
            continue
        value = _scalar(params[key])
        if value is not None:
            result[key] = value
    return result


def public_tool_output(tool_name: str, output: object) -> dict[str, object] | None:
    """只返回已知工具的白名单成功输出字段。"""
    if not isinstance(output, dict):
        return None
    result: dict[str, object] = {}
    for key in PUBLIC_TOOL_OUTPUT_KEYS.get(tool_name, ()):
        if key not in output:
            continue
        value = _scalar(output[key])
        if value is not None:
            result[key] = value
    return result or None


def public_error_message(value: object) -> str | None:
    """截断受控错误文本；绝不拼接堆栈或 Provider 原始响应。"""
    if not isinstance(value, str):
        return None
    text = value.replace("\x00", "").strip()
    if not text:
        return None
    return text[:MAX_PUBLIC_ERROR_CHARS]


def public_approval_request_data(
    *,
    tool_name: str | None,
    logical_call_id: str | None,
    risk_level: str | None,
    input_params: object,
) -> dict[str, object]:
    """构造最小披露的审批请求视图。

    有意省略 ``request_hash``、幂等键、租约/fencing 值，以及未知工具的原始参数。
    """
    data: dict[str, object] = {}
    if tool_name:
        data["tool_name"] = tool_name[:100]
    if logical_call_id:
        data["logical_call_id"] = logical_call_id[:100]
    if risk_level:
        data["risk_level"] = risk_level
    parameters = public_tool_input(tool_name or "", input_params)
    if parameters:
        data["parameters"] = parameters
    return data


def public_token_usage(value: object) -> dict[str, int | None] | None:
    """把内部 TokenUsage JSON 映射为冻结的 prompt/completion 字段名。

    缺失 Usage 保持 ``None``，合法的已上报零保持 ``0``；不暴露调用次数、
    attempt 计数或内部预算字段。
    """
    if not isinstance(value, dict):
        return None
    try:
        from app.agent.state import TokenUsage

        usage = TokenUsage.model_validate(value)
    except Exception:  # noqa: BLE001 - 损坏历史 Usage 不得伪造成零
        return None
    if usage.calls_with_usage == 0 and usage.calls_without_usage == 0:
        return None
    if not usage.usage_reported:
        # 部分调用缺失 Usage 时，已知计数只是下界，不能当作完整累计值公开。
        return {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}
    return {
        "prompt_tokens": usage.input_tokens,
        "completion_tokens": usage.output_tokens,
        "total_tokens": usage.total_or_none(),
    }


__all__ = [
    "MAX_PUBLIC_ERROR_CHARS",
    "MAX_PUBLIC_STRING_CHARS",
    "PUBLIC_TOOL_INPUT_KEYS",
    "PUBLIC_TOOL_OUTPUT_KEYS",
    "public_approval_request_data",
    "public_error_message",
    "public_token_usage",
    "public_tool_input",
    "public_tool_output",
]
