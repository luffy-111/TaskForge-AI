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
        "请使用 calculator 工具计算 (128 * 36) + 579，验证计算结果，并给出最终回答。",
        2,
        6_000,
        1,
        False,
        "基础计算；planner + verifier；结果必须为 5187",
    ),
    Scenario(
        "Q2",
        "请分两步完成：先计算 37 * 19，再基于该结果加上 11；给出每步结果和最终结果。",
        3,
        8_000,
        1,
        False,
        "多步骤依赖；允许模型给出更简单但合法的方案，分别记录目标与多步骤覆盖",
    ),
    Scenario(
        "Q3",
        "请计算 (128 * 36) + 579，并获取 Asia/Shanghai 的当前时间，分别给出计算结果和时间结果。",
        3,
        8_000,
        1,
        False,
        "calculator + get_current_time；不假设工具顺序",
    ),
    Scenario(
        "Q6",
        "复用 Q1 或 Q3 的真实 Task，创建独立 Conversation 并核对最终 Assistant Message。",
        0,
        0,
        2,
        False,
        "与 Q1/Q3 合并，0 额外模型调用",
    ),
    Scenario(
        "Q4",
        "请计算 144 / 12 并检查结果；若首次方案不可行，请修正后完成。",
        3,
        8_000,
        3,
        True,
        "真实重规划探索；首次成功即记录未触发，不宣称重规划已验收",
    ),
    Scenario(
        "Q5",
        "请判断：如果所有 A 都是 B，所有 B 都是 C，那么所有 A 都是 C 吗？请说明理由。",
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
