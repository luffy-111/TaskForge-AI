"""finalize 节点：只生成阶段性结果并写入 State；绝不写 Task/Run 终态（D03）。"""

from __future__ import annotations

from typing import Any

from app.agent.nodes.common import build_stage_answer
from app.agent.nodes.context import GraphServices


async def finalize_node(services: GraphServices, state: Any) -> dict[str, Any]:
    # 停机后不再生成新的阶段结果或写入最后一次 checkpoint。
    services.raise_if_shutdown()
    # 这里不检查租约写入、不更新数据库：最后一次 checkpoint 必须仍能看到
    # Run 处于 running，否则 FencedSaver 会拒绝写入。
    failed = state.get("stage_outcome") == "failed" or bool(state.get("failure_reason"))
    if failed:
        return {
            "final_answer": None,
            "stage_outcome": "failed",
            "status": "running",
            "next_action": None,
        }
    return {
        "final_answer": build_stage_answer(state),
        "stage_outcome": "completed",
        "failure_reason": None,
        "status": "running",
        "next_action": None,
    }
