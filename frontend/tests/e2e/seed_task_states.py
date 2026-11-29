"""Seed isolated E2E task/run states through the real database schema.

This script is test-only. It runs against the disposable PostgreSQL instance
started by ``run_backend.py`` and never touches a business database.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[3] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.models.approval import Approval  # noqa: E402
from app.models.execution_run import ExecutionRun  # noqa: E402
from app.models.execution_step import ExecutionStep  # noqa: E402
from app.models.task import Task  # noqa: E402
from app.models.tool_call import ToolCall  # noqa: E402
from app.models.user import User  # noqa: E402

DB_URL_FILE = Path(__file__).resolve().parents[2] / ".e2e-db-url"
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
                        {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200}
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
                        step_index=1,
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


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: seed_task_states.py <email> [status,status|all]", file=sys.stderr)
        return 2
    email = sys.argv[1]
    selection = sys.argv[2] if len(sys.argv) > 2 else "all"
    statuses = STATUSES if selection == "all" else [item.strip() for item in selection.split(",")]
    invalid = [item for item in statuses if item not in STATUSES]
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