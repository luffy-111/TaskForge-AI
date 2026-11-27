"""千问真实 Tool Calling 验证脚本（显式 opt-in，默认绝不执行）。

启用条件：
    1. 本地 .env 中设置 TASKFORGE_QWEN_ENABLED=true 及完整平台配置；
    2. 设置 TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED=true；
    3. 项目已实现并注册经过平台确认的协议 Adapter。

脚本只创建带 qwen-verify- 前缀的专属测试用户、Task 与 Run，验证结束后按
用户级联删除这些记录，不清理开发库中的其他数据。脚本不启动 Coordinator，
不新增公开 API，也不保存或打印 API Key。
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# 以 `uv run python scripts/verify_qwen_tool_calling.py` 执行时，确保可导入 app。
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import delete, func, select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker  # noqa: E402

from app.core.config import Settings, get_settings  # noqa: E402
from app.core.database import Database  # noqa: E402
from app.models.execution_run import ExecutionRun  # noqa: E402
from app.models.task import Task  # noqa: E402
from app.models.task_event import TaskEvent  # noqa: E402
from app.models.tool_call import ToolCall as ToolCallModel  # noqa: E402
from app.models.tool_result import ToolResult as ToolResultModel  # noqa: E402
from app.models.user import User  # noqa: E402
from app.providers.exceptions import ProviderConfigurationError  # noqa: E402
from app.providers.factory import (  # noqa: E402
    ProviderConfigurationStatus,
    build_provider,
    provider_configuration_status,
)
from app.providers.schemas import ChatMessage, LLMRequest, TokenUsage  # noqa: E402
from app.repositories.execution_run import ExecutionRunRepository, LeaseFence  # noqa: E402
from app.repositories.user import UserRepository  # noqa: E402
from app.services.tool_execution import (  # noqa: E402
    ToolExecutionContext,
    ToolExecutionResponse,
    ToolExecutionService,
)
from app.tools.registry import build_default_registry  # noqa: E402

MAX_MODEL_CALLS = 4
MAX_TOOL_CALLS = 4
MAX_ANSWER_CHARS = 1200

MATH_PROMPT = "请使用计算工具计算 (128 × 36) + 579，并根据工具结果给出答案。"
TIME_PROMPT = "请使用时间查询工具获取当前 UTC 时间和 Asia/Shanghai 时区时间，并说明两者时差。"


@dataclass
class ScenarioReport:
    label: str
    model_calls: int = 0
    tool_calls: int = 0
    usage: TokenUsage | None = None
    tool_results: list[ToolExecutionResponse] = field(default_factory=list)
    final_answer: str = ""
    request_ids: list[str | None] = field(default_factory=list)
    finish_reasons: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    persisted_calls: int = 0
    persisted_results: int = 0
    persisted_events: int = 0
    task_id: str = ""
    run_id: str = ""
    tool_call_evidence: list[dict[str, Any]] = field(default_factory=list)
    event_evidence: list[tuple[int, str]] = field(default_factory=list)


def _add_usage(total: TokenUsage | None, item: TokenUsage) -> TokenUsage | None:
    """累加多轮 Token Usage；任一轮缺失即整体保持 unknown，绝不以 0 补齐。"""
    if not item.usage_reported:
        return None if total is None else TokenUsage.unreported()
    if total is None:
        return item
    if not total.usage_reported:
        return total

    def _sum(left: int | None, right: int | None) -> int | None:
        if left is None or right is None:
            return None
        return left + right

    merged_extra: dict[str, int] = {}
    for source in (total.extra, item.extra):
        for key, value in source.items():
            merged_extra[key] = merged_extra.get(key, 0) + value
    input_tokens = _sum(total.input_tokens, item.input_tokens)
    output_tokens = _sum(total.output_tokens, item.output_tokens)
    total_tokens = _sum(total.total_tokens, item.total_tokens)
    if input_tokens is None and output_tokens is None and total_tokens is None:
        # 两轮各自只有互不重叠的计数时无法构成合法总量，保守标记为 unknown。
        return TokenUsage.unreported()
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        usage_reported=True,
        extra=merged_extra,
    )


def _print_usage(usage: TokenUsage | None) -> None:
    if usage is None or not usage.usage_reported:
        print("  token_usage=未由平台提供（unknown，不记为 0）")
        return
    print(
        "  token_usage="
        f"input={usage.input_tokens} output={usage.output_tokens} "
        f"total={usage.total_or_none()}"
    )


async def _create_run(
    session_factory: async_sessionmaker[Any],
    *,
    user_id: Any,
    objective: str,
    owner: str,
) -> tuple[ExecutionRun, LeaseFence]:
    async with session_factory() as session:
        task = Task(
            user_id=user_id,
            objective=objective,
            title="qwen-verify",
            status="pending",
        )
        session.add(task)
        await session.flush()
        run = await ExecutionRunRepository(session).create_initial(task_id=task.id)
        await session.commit()
        run_id = run.id
    async with session_factory() as session:
        repository = ExecutionRunRepository(session)
        fence = await repository.acquire_lease(run_id, owner=owner, ttl_seconds=120)
        if fence is None:
            raise RuntimeError("无法获取验证 Run 的执行租约")
        updated = await repository.update_status_fenced(
            run_id, fence, new_status="running", expected_from="pending"
        )
        if not updated:
            raise RuntimeError("无法将验证 Run 置为 running")
        await session.commit()
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        if run is None:
            raise RuntimeError("验证 Run 创建后不可见")
        return run, fence


async def _run_scenario(
    *,
    label: str,
    prompt: str,
    provider: Any,
    service: ToolExecutionService,
    session_factory: async_sessionmaker[Any],
    user_id: Any,
    registry: Any,
) -> ScenarioReport:
    report = ScenarioReport(label=label)
    run, fence = await _create_run(
        session_factory,
        user_id=user_id,
        objective=f"qwen-verify: {label}",
        owner=f"qwen-verify-{label}",
    )
    report.task_id = str(run.task_id)
    report.run_id = str(run.id)
    context = ToolExecutionContext(
        task_id=run.task_id,
        run_id=run.id,
        user_id=user_id,
        step_logical_id=f"verify_{label}",
    )
    messages: list[ChatMessage] = [
        ChatMessage(
            role="system",
            content=(
                "你是 TaskForge 的验证助手。只使用已提供的工具获取事实，" "不要编造工具结果。"
            ),
        ),
        ChatMessage(role="user", content=prompt),
    ]
    tools = registry.provider_definitions()

    while report.model_calls < MAX_MODEL_CALLS:
        request = LLMRequest(messages=messages, tools=tools, tool_choice="auto")
        response = await provider.chat_completion(request)
        report.model_calls += 1
        report.request_ids.append(response.request_id)
        report.finish_reasons.append(response.finish_reason)
        report.usage = _add_usage(report.usage, response.usage)
        print(
            f"[{label}] 模型第 {report.model_calls} 轮: "
            f"finish_reason={response.finish_reason} "
            f"tool_calls={len(response.tool_calls)} request_id={response.request_id}"
        )

        if not response.tool_calls:
            report.final_answer = response.content or ""
            break

        messages.append(response.assistant_message())
        for index, call in enumerate(response.tool_calls):
            report.tool_calls += 1
            if report.tool_calls > MAX_TOOL_CALLS:
                raise RuntimeError(f"工具调用次数超过上限 {MAX_TOOL_CALLS}")
            result = await service.execute(
                call,
                context=context,
                fence=fence,
                call_index=index,
                logical_call_id=f"{label}-{report.model_calls}-{index}",
            )
            report.tool_results.append(result)
            messages.append(result.to_provider_response().to_message())
            print(
                f"[{label}] 工具 {call.name} outcome={result.outcome} "
                f"attempt={result.attempt_number} tool_call_id={result.tool_call_id}"
            )
            if result.data is not None:
                print(f"[{label}] 工具结果: {result.data}")
            elif result.error_message:
                print(f"[{label}] 工具错误: {result.error_type}: {result.error_message}")
    else:
        raise RuntimeError(f"模型调用次数超过上限 {MAX_MODEL_CALLS}，停止验证")

    async with session_factory() as session:
        report.persisted_calls = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ToolCallModel)
                    .where(ToolCallModel.run_id == run.id)
                )
            ).scalar_one()
        )
        report.persisted_results = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ToolResultModel)
                    .join(ToolCallModel, ToolCallModel.id == ToolResultModel.tool_call_id)
                    .where(ToolCallModel.run_id == run.id)
                )
            ).scalar_one()
        )
        report.persisted_events = int(
            (
                await session.execute(
                    select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == run.id)
                )
            ).scalar_one()
        )
        call_rows = (
            (
                await session.execute(
                    select(ToolCallModel)
                    .where(ToolCallModel.run_id == run.id)
                    .order_by(ToolCallModel.created_at)
                )
            )
            .scalars()
            .all()
        )
        for call_row in call_rows:
            attempt_rows = (
                (
                    await session.execute(
                        select(ToolResultModel)
                        .where(ToolResultModel.tool_call_id == call_row.id)
                        .order_by(ToolResultModel.attempt_number)
                    )
                )
                .scalars()
                .all()
            )
            report.tool_call_evidence.append(
                {
                    "tool_call_id": str(call_row.id),
                    "model_tool_call_id": call_row.model_tool_call_id,
                    "tool_name": call_row.tool_name,
                    "status": call_row.status,
                    "retry_count": call_row.retry_count,
                    "attempts": [
                        (attempt_row.attempt_number, attempt_row.outcome)
                        for attempt_row in attempt_rows
                    ],
                }
            )
        event_rows = (
            (
                await session.execute(
                    select(TaskEvent)
                    .where(TaskEvent.run_id == run.id)
                    .order_by(TaskEvent.sequence_number)
                )
            )
            .scalars()
            .all()
        )
        report.event_evidence = [
            (event_row.sequence_number, event_row.event_type) for event_row in event_rows
        ]
    return report


def _validate_persistence(report: ScenarioReport) -> list[str]:
    failures: list[str] = []
    if report.persisted_calls < 1:
        failures.append("tool_calls 未真实持久化")
    if report.persisted_results < 1:
        failures.append("tool_results 未真实持久化")
    if report.persisted_events < 1:
        failures.append("Run 级工具事件未真实持久化")
    if report.usage is None or not report.usage.usage_reported:
        failures.append("平台未返回 Token Usage，无法完成用量验收")
    return failures


def _validate_finish_reasons(report: ScenarioReport) -> list[str]:
    failures: list[str] = []
    if not report.finish_reasons:
        failures.append("没有收到任何模型响应")
        return failures
    for index, reason in enumerate(report.finish_reasons, start=1):
        if reason in {"length", "content_filter", "error"}:
            failures.append(f"第 {index} 轮 finish_reason={reason}，不得视为成功")
        elif reason == "unknown":
            failures.append(f"第 {index} 轮 finish_reason 未知")
    if report.finish_reasons[-1] != "stop":
        failures.append(f"最终 finish_reason={report.finish_reasons[-1]}，不是 stop")
    return failures


def _validate_math(report: ScenarioReport) -> list[str]:
    failures: list[str] = _validate_persistence(report)
    failures.extend(_validate_finish_reasons(report))
    calculator_results = [
        item
        for item in report.tool_results
        if item.tool_name == "calculator" and item.outcome == "succeeded"
    ]
    if not calculator_results:
        failures.append("模型没有成功执行 calculator 工具")
    elif calculator_results[0].data is None or calculator_results[0].data.get("value") != 5187:
        failures.append("calculator 工具结果不是 5187")
    if "5187" not in report.final_answer:
        failures.append("最终回答未包含工具结果 5187")
    if report.model_calls < 2:
        failures.append("未观察到第二轮模型调用（工具结果未回传模型）")
    return failures


def _validate_time(report: ScenarioReport) -> list[str]:
    failures: list[str] = _validate_persistence(report)
    failures.extend(_validate_finish_reasons(report))
    time_results = [
        item
        for item in report.tool_results
        if item.tool_name == "get_current_time" and item.outcome == "succeeded"
    ]
    if not time_results:
        failures.append("模型没有成功执行 get_current_time 工具")
    for result in time_results:
        data = result.data or {}
        if not str(data.get("iso8601", "")).endswith(("+00:00", "+08:00")):
            failures.append("时间结果缺少明确的 UTC 偏移")
            break
    timezones = {str((result.data or {}).get("timezone", "")) for result in time_results}
    utc_aliases = {"UTC", "Etc/UTC", "GMT", "Etc/GMT"}
    if not timezones & utc_aliases:
        failures.append("未获取 UTC 时间")
    if "Asia/Shanghai" not in timezones:
        failures.append("未获取 Asia/Shanghai 时间")
    if not report.final_answer.strip():
        failures.append("模型没有生成最终回答")
    elif not any(token in report.final_answer for token in ("8", "八")):
        failures.append("最终回答未说明 8 小时时差")
    return failures


async def _cleanup(session_factory: async_sessionmaker[Any], user_id: Any) -> None:
    async with session_factory() as session:
        await session.execute(delete(User).where(User.id == user_id))
        await session.commit()


def _print_missing(status: ProviderConfigurationStatus) -> None:
    """只打印缺失变量名与原因，绝不打印配置值。"""
    if status.missing:
        print("缺失配置（只列变量名，不打印值）：")
        for name in status.missing:
            print(f"  - {name}")
    if status.reason:
        print(f"原因: {status.reason}")


def _print_status(settings: Settings) -> int | None:
    status = provider_configuration_status(settings)
    if not settings.qwen_integration_test_enabled:
        print(
            "真实千问验证默认关闭。请在本地 .env 设置：\n"
            "  TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED=true\n"
            "并完成千问平台协议、URL、模型与 Key 的确认。"
        )
        _print_missing(status)
        return 2
    if not status.ready:
        print("千问 Provider 尚未就绪，未发起任何真实请求。")
        _print_missing(status)
        return 3
    return None


async def main() -> int:
    settings = get_settings()
    early_exit = _print_status(settings)
    if early_exit is not None:
        return early_exit

    try:
        provider = build_provider(settings)
    except ProviderConfigurationError as exc:
        print(f"无法构建千问 Provider，未发起真实请求: {exc}")
        return 4

    database = Database(settings)
    session_factory = async_sessionmaker(database.engine, expire_on_commit=False)
    registry = build_default_registry()
    service = ToolExecutionService(session_factory=session_factory, registry=registry)
    user_id: Any | None = None
    exit_code = 0
    cleanup_failed = False
    try:
        async with session_factory() as session:
            user = await UserRepository(session).create(
                email=f"qwen-verify-{run_token()}@example.invalid",
                password_hash="verification-only",
                nickname="qwen-verify",
            )
            await session.commit()
            user_id = user.id

        math_report = await _run_scenario(
            label="math",
            prompt=MATH_PROMPT,
            provider=provider,
            service=service,
            session_factory=session_factory,
            user_id=user_id,
            registry=registry,
        )
        time_report = await _run_scenario(
            label="time",
            prompt=TIME_PROMPT,
            provider=provider,
            service=service,
            session_factory=session_factory,
            user_id=user_id,
            registry=registry,
        )

        math_report.failures = _validate_math(math_report)
        time_report.failures = _validate_time(time_report)

        for report in (math_report, time_report):
            print(f"\n=== 场景 {report.label} ===")
            print(
                f"  model_calls={report.model_calls} tool_calls={report.tool_calls} "
                f"request_ids={report.request_ids} "
                f"finish_reasons={report.finish_reasons}"
            )
            print(
                "  持久化="
                f"tool_calls:{report.persisted_calls} "
                f"tool_results:{report.persisted_results} "
                f"events:{report.persisted_events}"
            )
            print(f"  task_id={report.task_id} run_id={report.run_id}")
            for evidence in report.tool_call_evidence:
                print(
                    "  工具调用="
                    f"id:{evidence['tool_call_id']} "
                    f"model_tool_call_id:{evidence['model_tool_call_id']} "
                    f"name:{evidence['tool_name']} status:{evidence['status']} "
                    f"retry_count:{evidence['retry_count']} "
                    f"attempts:{evidence['attempts']}"
                )
            print(f"  run_events={report.event_evidence}")
            _print_usage(report.usage)
            print(f"  final_answer={report.final_answer[:MAX_ANSWER_CHARS]}")
            if report.failures:
                exit_code = 1
                print("  验证失败:")
                for failure in report.failures:
                    print(f"    - {failure}")
            else:
                print("  验证通过")
    finally:
        if user_id is not None:
            try:
                await _cleanup(session_factory, user_id)
            except Exception as exc:  # noqa: BLE001 - 清理失败必须显式报告且不掩盖退出码
                cleanup_failed = True
                print(f"\n清理失败: {type(exc).__name__}: {str(exc)[:200]}")
            else:
                print("\n已清理本轮 qwen-verify 专属测试用户及其级联记录。")
        try:
            await provider.aclose()
        finally:
            await database.dispose()
    if cleanup_failed:
        exit_code = 1
    return exit_code


def run_token() -> str:
    import uuid

    return uuid.uuid4().hex[:12]


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
