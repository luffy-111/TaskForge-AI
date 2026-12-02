"""Pinned Q1-Q6 acceptance scenarios and planned budgets (no execution)."""

from __future__ import annotations

from dataclasses import dataclass

PLANNED_HTTP_ATTEMPTS = 13
PLANNED_TOKEN_ESTIMATE = 35_000
BATCH_HTTP_ATTEMPTS = 30
BATCH_TOKEN_LIMIT = 60_000


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    objective: str
    max_attempts: int
    max_token_estimate: int
    priority: int
    optional: bool
    notes: str


SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "Q1",
        "请计算(128×36)+579，使用计算器工具完成计算并验证结果，给出最终答案。",
        2,
        5_000,
        1,
        False,
        "基础计算；planner + verifier；结果必须为 5187；Q6 合并到本场景",
    ),
    Scenario(
        "Q2",
        "请分别计算(24+18)×7和144÷12，最后验证两个结果是否分别正确。"
        "请将任务拆分为独立计算步骤，并在两项计算完成后安排总结验证步骤，输出完整结果。",
        3,
        8_000,
        1,
        False,
        "多步骤依赖；期望 294 与 12；允许更简单但合法的计划，分别记录目标与多步骤覆盖",
    ),
    Scenario(
        "Q3",
        "请使用计算器计算365×24，同时获取Asia/Shanghai时区的当前时间，"
        "分别给出计算结果和带时区的时间结果，并验证所使用的工具结果。",
        3,
        8_000,
        1,
        False,
        "calculator + get_current_time；期望 8760；不假设工具顺序",
    ),
    Scenario(
        "Q6",
        "复用 Q1 的真实 Task，核对 USER Message 与自动生成的 Assistant Message。",
        0,
        0,
        2,
        False,
        "与 Q1 合并，0 额外模型调用；API 与浏览器联合验收",
    ),
    Scenario(
        "Q4",
        "请计算(96÷8)+(17×3)，并检查计算表达式与最终结果是否一致。"
        "如果发现计算或验证失败，请依据实际错误调整计划。",
        3,
        9_000,
        3,
        True,
        "真实重规划探索；期望 63；首次成功即记录未触发，不宣称重规划已验收",
    ),
    Scenario(
        "Q5",
        "已知所有A都属于B，所有B都属于C。请判断所有A是否都属于C，并给出简短结论。"
        "无需使用外部工具。",
        2,
        5_000,
        3,
        True,
        "无工具推理探索；当前 reasoning step 只持久化描述，记录为能力边界",
    ),
)


def planned_totals() -> tuple[int, int]:
    return (
        sum(item.max_attempts for item in SCENARIOS),
        sum(item.max_token_estimate for item in SCENARIOS),
    )


__all__ = [
    "BATCH_HTTP_ATTEMPTS",
    "BATCH_TOKEN_LIMIT",
    "PLANNED_HTTP_ATTEMPTS",
    "PLANNED_TOKEN_ESTIMATE",
    "SCENARIOS",
    "Scenario",
    "planned_totals",
]
