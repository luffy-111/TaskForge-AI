"""Seed isolated E2E task/run states through the real database schema.

This script is test-only. It runs against the disposable PostgreSQL instance
started by ``run_backend.py`` and never touches a business database.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[3] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.models.approval import Approval  # noqa: E402
from app.models.execution_run import ExecutionRun  # noqa: E402
from app.models.execution_step import ExecutionStep  # noqa: E402
from app.models.task import Task  # noqa: E402
from app.models.tool_call import ToolCall  # noqa: E402
from app.models.tool_result import ToolResult  # noqa: E402
from app.models.user import User  # noqa: E402

def _db_url_file() -> Path:
    configured = os.environ.get("E2E_DB_URL_FILE", "").strip()
    if configured:
        return Path(configured)
    run_id = os.environ.get("E2E_RUN_ID", "").strip()
    if run_id:
        return Path(__file__).resolve().parents[2] / "test-results" / f"e2e-db-url-{run_id}.txt"
    return Path(__file__).resolve().parents[2] / ".e2e-db-url"


DB_URL_FILE = _db_url_file()
PREFIX = "【E2E夹具】"
STATUSES = [
    "pending",
    "running",
    "waiting_approval",
    "completed",
    "failed",
    "cancelled",
]
LABELS = {
    "pending": "待执行",
    "running": "执行中",
    "waiting_approval": "等待审批",
    "completed": "已完成",
    "failed": "执行失败",
    "cancelled": "已取消",
}
TERMINAL = {"completed", "failed", "cancelled"}
DETAIL_ANSWER = """# 最终回答

计算结果为 **5187**。

- 工具：`calculator`
- 表达式：`(128 * 36) + 579`

```json
{"value": 5187, "value_type": "int"}
```

以上结果来自真实工具调用与持久化执行证据。"""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def _seed(email: str, statuses: list[str]) -> dict[str, str]:
    database_url = DB_URL_FILE.read_text(encoding="utf-8").strip()
    engine = create_async_engine(database_url, pool_size=1, max_overflow=0)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)
    created: dict[str, str] = {}
    try:
        async with factory() as session:
            user = (
                await session.execute(select(User).where(User.email == email))
            ).scalar_one_or_none()
            if user is None:
                raise RuntimeError(f"E2E user not found: {email}")

            old_ids = list(
                (
                    await session.execute(
                        select(Task.id).where(
                            Task.user_id == user.id,
                            Task.objective.like(f"{PREFIX}%"),
                        )
                    )
                )
                .scalars()
                .all()
            )
            if old_ids:
                await session.execute(delete(Task).where(Task.id.in_(old_ids)))
                await session.flush()

            if statuses == ["detail"]:
                created = await _seed_detail(session, user, now)
                await session.commit()
                return created

            for index, status in enumerate(statuses):
                created_at = now - timedelta(minutes=(len(statuses) - index) * 10)
                started_at = None if status == "pending" else created_at + timedelta(minutes=1)
                completed_at = (
                    created_at + timedelta(minutes=4) if status in TERMINAL else None
                )
                task = Task(
                    user_id=user.id,
                    objective=f"{PREFIX}{LABELS[status]}任务",
                    status=status,
                    total_tokens=0,
                    cost_status="unknown",
                    final_answer=(
                        f"# 已完成\n\n{LABELS[status]}任务的真实终态回答。"
                        if status == "completed"
                        else None
                    ),
                    started_at=started_at,
                    completed_at=completed_at,
                    created_at=created_at,
                    updated_at=completed_at or started_at or created_at,
                )
                session.add(task)
                await session.flush()

                run = ExecutionRun(
                    task_id=task.id,
                    run_number=1,
                    thread_id=f"e2e-{uuid.uuid4()}",
                    status=status,
                    started_at=started_at,
                    completed_at=completed_at,
                    token_usage=(
                        {
                            "input_tokens": 120,
                            "output_tokens": 80,
                            "total_tokens": 200,
                            "usage_reported": True,
                            "calls_with_usage": 1,
                            "calls_without_usage": 0,
                        }
                        if status == "completed"
                        else None
                    ),
                    created_at=created_at,
                    updated_at=completed_at or started_at or created_at,
                )
                session.add(run)
                await session.flush()

                step: ExecutionStep | None = None
                tool_call: ToolCall | None = None
                if status in {"running", "waiting_approval", "completed", "failed"}:
                    step_status = {
                        "running": "running",
                        "waiting_approval": "completed",
                        "completed": "completed",
                        "failed": "failed",
                    }[status]
                    step_type = "reasoning" if status == "waiting_approval" else "tool"
                    step = ExecutionStep(
                        run_id=run.id,
                        logical_id="logical-step-1",
                        plan_version=1,
                        step_index=0,
                        step_type=step_type,
                        name="E2E 夹具执行步骤",
                        description="用于验证前端状态语义的隔离测试步骤",
                        status=step_status,
                        attempt_count=1,
                        error_message="E2E 夹具步骤失败" if status == "failed" else None,
                        started_at=started_at,
                        completed_at=(
                            completed_at
                            if step_status == "failed"
                            else (started_at + timedelta(minutes=1))
                            if step_status == "completed" and started_at
                            else None
                        ),
                        created_at=created_at,
                        updated_at=completed_at or started_at or created_at,
                    )
                    session.add(step)
                    await session.flush()

                if status in {"running", "waiting_approval", "completed", "failed"}:
                    call_status = {
                        "running": "running",
                        "waiting_approval": "pending",
                        "completed": "completed",
                        "failed": "failed",
                    }[status]
                    request_hash = _hash(f"{task.id}:{status}")
                    tool_call = ToolCall(
                        run_id=run.id,
                        step_id=step.id if step else None,
                        logical_call_id="logical-call-1",
                        tool_name="calculator",
                        tool_version="1.0.0",
                        request_hash=request_hash,
                        input_params={"expression": "1+1"},
                        status=call_status,
                        retry_count=0,
                        max_retries=3,
                        timeout_seconds=60,
                        risk_level="high" if status == "waiting_approval" else "low",
                        requires_approval=status == "waiting_approval",
                        supports_idempotency=True,
                        started_at=started_at if call_status != "pending" else None,
                        completed_at=(
                            completed_at
                            if call_status in {"completed", "failed", "uncertain"}
                            else None
                        ),
                        created_at=created_at,
                        updated_at=completed_at or started_at or created_at,
                    )
                    session.add(tool_call)
                    await session.flush()

                    if status in {"completed", "failed"}:
                        session.add(
                            ToolResult(
                                tool_call_id=tool_call.id,
                                attempt_number=1,
                                outcome="succeeded" if status == "completed" else "failed",
                                output_data=(
                                    {
                                        "expression": "1+1",
                                        "value": 2,
                                        "value_type": "int",
                                        "display": "2",
                                        "precision": "exact_integer",
                                    }
                                    if status == "completed"
                                    else None
                                ),
                                error_type=None if status == "completed" else "tool_error",
                                error_message=(
                                    None if status == "completed" else "E2E 夹具工具执行失败"
                                ),
                                execution_time_ms=4,
                                raw_response=None,
                                created_at=completed_at or now,
                            )
                        )

                    if status == "waiting_approval":
                        session.add(
                            Approval(
                                task_id=task.id,
                                run_id=run.id,
                                user_id=user.id,
                                tool_call_id=tool_call.id,
                                approval_type="tool",
                                title="E2E 高风险工具审批",
                                description="隔离测试夹具：等待人工审批",
                                risk_level="high",
                                request_data={"expression": "1+1"},
                                request_hash=request_hash,
                                status="pending",
                                expires_at=now + timedelta(minutes=30),
                                version=0,
                                created_at=created_at,
                                updated_at=created_at,
                            )
                        )

                created[status] = str(task.id)
            await session.commit()
    finally:
        await engine.dispose()
    return created


def _detail_step(
    *,
    run_id: uuid.UUID,
    logical_id: str,
    plan_version: int,
    step_index: int,
    name: str,
    description: str,
    status: str,
    started_at: datetime,
    completed_at: datetime | None,
    error_message: str | None = None,
    attempt_count: int = 1,
) -> ExecutionStep:
    return ExecutionStep(
        run_id=run_id,
        logical_id=logical_id,
        plan_version=plan_version,
        step_index=step_index,
        step_type="tool",
        name=name,
        description=description,
        status=status,
        attempt_count=attempt_count,
        error_message=error_message,
        started_at=started_at,
        completed_at=completed_at,
        created_at=started_at,
        updated_at=completed_at or started_at,
    )


def _detail_call(
    *,
    run_id: uuid.UUID,
    step_id: uuid.UUID,
    logical_call_id: str,
    expression: str,
    status: str,
    started_at: datetime,
    completed_at: datetime | None,
    retry_count: int = 0,
) -> ToolCall:
    return ToolCall(
        run_id=run_id,
        step_id=step_id,
        logical_call_id=logical_call_id,
        tool_name="calculator",
        tool_version="1.0.0",
        request_hash=_hash(f"{logical_call_id}:{expression}"),
        input_params={"expression": expression},
        status=status,
        retry_count=retry_count,
        max_retries=3,
        timeout_seconds=60,
        risk_level="low",
        requires_approval=False,
        supports_idempotency=True,
        started_at=started_at,
        completed_at=completed_at,
        created_at=started_at,
        updated_at=completed_at or started_at,
    )


async def _seed_detail(session: AsyncSession, user: User, now: datetime) -> dict[str, str]:
    """Rich detail fixture: two runs, two plan versions, attempts and final answer."""
    created_at = now - timedelta(minutes=30)
    started_at = created_at + timedelta(minutes=1)
    completed_at = now - timedelta(minutes=5)
    task = Task(
        user_id=user.id,
        objective=f"{PREFIX}详情任务：计算 (128 * 36) + 579",
        status="completed",
        final_answer=DETAIL_ANSWER,
        total_tokens=0,
        cost_status="unknown",
        started_at=started_at,
        completed_at=completed_at,
        created_at=created_at,
        updated_at=completed_at,
    )
    session.add(task)
    await session.flush()

    failed_run = ExecutionRun(
        task_id=task.id,
        run_number=1,
        thread_id=f"e2e-detail-{uuid.uuid4()}",
        status="failed",
        retry_count=1,
        replan_count=1,
        error_message="E2E 夹具首次运行失败",
        started_at=started_at,
        completed_at=started_at + timedelta(minutes=2),
        created_at=created_at,
        updated_at=started_at + timedelta(minutes=2),
    )
    session.add(failed_run)
    await session.flush()

    failed_step = _detail_step(
        run_id=failed_run.id,
        logical_id="calc_old",
        plan_version=1,
        step_index=0,
        name="首次计算",
        description="首次尝试调用计算器",
        status="failed",
        started_at=started_at,
        completed_at=started_at + timedelta(minutes=1),
        error_message="第一次尝试失败：工具执行超时",
    )
    session.add(failed_step)
    await session.flush()

    failed_call = _detail_call(
        run_id=failed_run.id,
        step_id=failed_step.id,
        logical_call_id="logical-call-failed",
        expression="(128 * 36) + 579",
        status="failed",
        started_at=started_at,
        completed_at=started_at + timedelta(minutes=1),
    )
    session.add(failed_call)
    await session.flush()
    session.add(
        ToolResult(
            tool_call_id=failed_call.id,
            attempt_number=1,
            outcome="failed",
            output_data=None,
            error_type="tool_timeout",
            error_message="第一次尝试失败：工具执行超时",
            execution_time_ms=60000,
            raw_response=None,
            created_at=started_at + timedelta(minutes=1),
        )
    )

    success_run = ExecutionRun(
        task_id=task.id,
        run_number=2,
        thread_id=f"e2e-detail-{uuid.uuid4()}",
        status="completed",
        retry_count=0,
        replan_count=1,
        token_usage={
            "input_tokens": 120,
            "output_tokens": 30,
            "total_tokens": 150,
            "usage_reported": True,
            "calls_with_usage": 1,
            "calls_without_usage": 0,
        },
        started_at=started_at + timedelta(minutes=3),
        completed_at=completed_at,
        created_at=started_at + timedelta(minutes=3),
        updated_at=completed_at,
    )
    session.add(success_run)
    await session.flush()

    version_one = _detail_step(
        run_id=success_run.id,
        logical_id="calc_v1",
        plan_version=1,
        step_index=0,
        name="计算表达式（计划 v1）",
        description="首次计划中的计算步骤",
        status="completed",
        started_at=started_at + timedelta(minutes=3),
        completed_at=started_at + timedelta(minutes=4),
    )
    version_two = _detail_step(
        run_id=success_run.id,
        logical_id="calc_v2",
        plan_version=2,
        step_index=0,
        name="重新规划后的计算步骤",
        description="重规划版本保留历史步骤",
        status="completed",
        started_at=started_at + timedelta(minutes=5),
        completed_at=started_at + timedelta(minutes=6),
    )
    session.add_all([version_one, version_two])
    await session.flush()

    retried_call = _detail_call(
        run_id=success_run.id,
        step_id=version_one.id,
        logical_call_id="logical-call-1",
        expression="(128 * 36) + 579",
        status="completed",
        started_at=started_at + timedelta(minutes=3),
        completed_at=started_at + timedelta(minutes=4),
        retry_count=1,
    )
    second_call = _detail_call(
        run_id=success_run.id,
        step_id=version_two.id,
        logical_call_id="logical-call-2",
        expression="2592 + 579",
        status="completed",
        started_at=started_at + timedelta(minutes=5),
        completed_at=started_at + timedelta(minutes=6),
    )
    session.add_all([retried_call, second_call])
    await session.flush()

    session.add_all(
        [
            ToolResult(
                tool_call_id=retried_call.id,
                attempt_number=1,
                outcome="failed",
                output_data=None,
                error_type="tool_timeout",
                error_message="第 1 次尝试超时",
                execution_time_ms=60000,
                raw_response=None,
                created_at=started_at + timedelta(minutes=3, seconds=30),
            ),
            ToolResult(
                tool_call_id=retried_call.id,
                attempt_number=2,
                outcome="succeeded",
                output_data={
                    "expression": "(128 * 36) + 579",
                    "value": 5187,
                    "value_type": "int",
                    "display": "5187",
                    "precision": "exact_integer",
                },
                error_type=None,
                error_message=None,
                execution_time_ms=6,
                raw_response=None,
                created_at=started_at + timedelta(minutes=4),
            ),
            ToolResult(
                tool_call_id=second_call.id,
                attempt_number=1,
                outcome="succeeded",
                output_data={
                    "expression": "2592 + 579",
                    "value": 5187,
                    "value_type": "int",
                    "display": "5187",
                    "precision": "exact_integer",
                },
                error_type=None,
                error_message=None,
                execution_time_ms=4,
                raw_response=None,
                created_at=started_at + timedelta(minutes=6),
            ),
        ]
    )
    return {"detail": str(task.id)}


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: seed_task_states.py <email> [status,status|all]", file=sys.stderr)
        return 2
    email = sys.argv[1]
    selection = sys.argv[2] if len(sys.argv) > 2 else "all"
    if selection == "detail":
        statuses = ["detail"]
    else:
        statuses = STATUSES if selection == "all" else [item.strip() for item in selection.split(",")]
    invalid = [item for item in statuses if item not in STATUSES and item != "detail"]
    if invalid:
        print(f"invalid statuses: {invalid}", file=sys.stderr)
        return 2
    if not DB_URL_FILE.exists():
        print(f"database URL file missing: {DB_URL_FILE}", file=sys.stderr)
        return 1
    result = asyncio.run(_seed(email, statuses))
    print(json.dumps({"email": email, "tasks": result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())