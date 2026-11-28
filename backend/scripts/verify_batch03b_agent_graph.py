"""Batch 03-B 真实 PostgreSQL 16 验收脚本（不调用真实模型）。

安全边界：
    1. 在现有 PostgreSQL 实例中创建唯一命名的临时数据库，执行 Alembic 迁移；
    2. 所有验收数据只存在于该临时数据库；
    3. 结束后删除临时数据库；不 TRUNCATE、不修改现有 taskforge 库数据；
    4. 使用 FakeProvider 驱动真实 LangGraph、真实工具与真实 Checkpoint；
    5. 不加载千问 Provider、不发起任何外部网络请求、不打印数据库凭据。

用法：
    uv run python scripts/verify_batch03b_agent_graph.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# psycopg 的异步连接在 Windows 上需要 selector 事件循环；必须在 asyncio.run 之前设置。
if sys.platform == "win32":
    _selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if _selector_policy is not None:
        asyncio.set_event_loop_policy(_selector_policy())

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import select, text, update  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.agent.checkpoint import CheckpointManager  # noqa: E402
from app.agent.errors import LeaseLostError  # noqa: E402
from app.agent.manager import ExecutionContext  # noqa: E402
from app.agent.runtime import GraphExecutionHandler  # noqa: E402
from app.agent.semantic_verifier import SEMANTIC_VERIFIER_MARKER  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.database import Database  # noqa: E402
from app.models.execution_run import ExecutionRun  # noqa: E402
from app.models.execution_step import ExecutionStep  # noqa: E402
from app.models.task import Task  # noqa: E402
from app.models.task_event import TaskEvent  # noqa: E402
from app.models.tool_call import ToolCall  # noqa: E402
from app.providers.base import AttemptGuard, BaseProvider  # noqa: E402
from app.providers.fake import FakeProvider  # noqa: E402
from app.providers.schemas import (  # noqa: E402
    LLMRequest,
    LLMResponse,
    ModelCapabilities,
    TokenUsage,
)
from app.repositories.execution_run import (  # noqa: E402
    ClaimedRun,
    ExecutionRunRepository,
    LeaseFence,
)
from app.repositories.user import UserRepository  # noqa: E402
from app.services.run import RunStateService  # noqa: E402
from app.tools.current_time import CurrentTimeTool  # noqa: E402
from app.tools.registry import ToolRegistry, build_default_registry  # noqa: E402


@dataclass
class AcceptanceReport:
    checks: list[str] = field(default_factory=list)

    def ok(self, message: str) -> None:
        self.checks.append(message)
        print(f"PASS {message}")


@dataclass(frozen=True)
class RunFixture:
    user_id: uuid.UUID
    task_id: uuid.UUID
    run_id: uuid.UUID
    thread_id: str
    fence: LeaseFence

    def context(self, *, fence: LeaseFence | None = None) -> ExecutionContext:
        effective = fence or self.fence
        return ExecutionContext(
            run_id=self.run_id,
            task_id=self.task_id,
            user_id=self.user_id,
            instance_id=effective.owner,
            fence=effective,
            shutdown_event=asyncio.Event(),
        )


def _plan_payload(
    steps: list[dict[str, Any]], *, acceptance: list[str] | None = None
) -> dict[str, Any]:
    return {
        "steps": steps,
        "acceptance_criteria": acceptance or ["阶段性完成"],
    }


def _step_payload(
    step_id: str,
    *,
    tool_name: str = "calculator",
    tool_args: dict[str, Any] | None = None,
    depends_on: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": step_id,
        "name": f"步骤 {step_id}",
        "description": "执行步骤",
        "tool_name": tool_name,
        "tool_args": tool_args if tool_args is not None else {"expression": "1+1"},
        "depends_on": depends_on or [],
        "completion_criteria": ["完成"],
    }


def _response(payload: dict[str, Any], *, usage: TokenUsage | None = None) -> LLMResponse:
    return LLMResponse(
        model="fake-model",
        content=json.dumps(payload),
        finish_reason="stop",
        usage=usage or TokenUsage.unreported(),
    )


AUTO_VERIFIER_USAGE = TokenUsage(
    input_tokens=1, output_tokens=1, total_tokens=2, usage_reported=True
)


class _VerificationAwareProvider(BaseProvider):
    """03-C acceptance double: auto-passes semantic verification with real IDs.

    Planning/replanning still go to the scripted FakeProvider. The verifier
    attempt is reserved/confirmed through the persistent budget guard.
    """

    def __init__(self, inner: BaseProvider) -> None:
        self._inner = inner

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._inner.capabilities

    async def chat_completion(
        self, request: LLMRequest, *, attempt_guard: AttemptGuard | None = None
    ) -> LLMResponse:
        if not any(
            message.content and SEMANTIC_VERIFIER_MARKER in message.content
            for message in request.messages
        ):
            return await self._inner.chat_completion(request, attempt_guard=attempt_guard)
        permit = await attempt_guard.before_attempt(60.0) if attempt_guard is not None else None
        response = LLMResponse(
            model="auto-verifier",
            request_id="auto-verifier",
            content=json.dumps(_verifier_pass_payload(request)),
            finish_reason="stop",
            usage=AUTO_VERIFIER_USAGE,
        )
        if attempt_guard is not None and permit is not None:
            await attempt_guard.after_attempt(
                permit, AUTO_VERIFIER_USAGE, request_id=response.request_id
            )
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _verifier_pass_payload(request: LLMRequest) -> dict[str, Any]:
    user = next(
        (message.content for message in reversed(request.messages) if message.role == "user"),
        None,
    )
    if user is None or "{" not in user:
        raise AssertionError("auto verifier did not receive a JSON prompt")
    payload = json.loads(user[user.index("{") :])
    data = payload["evidence_catalog_data"]
    current = data["current_steps"]
    if not current:
        raise AssertionError("auto verifier has no current steps to cite")
    evidence: list[dict[str, str]] = [{"kind": "step", "id": current[0]["id"]}]
    if any(step.get("tool_name") for step in current):
        succeeded = [
            result
            for result in data.get("tool_results", [])
            if result.get("outcome") == "succeeded"
        ]
        if not succeeded:
            raise AssertionError("auto verifier has no successful tool result to cite")
        evidence.append({"kind": "tool_result", "id": succeeded[0]["id"]})
    return {
        "status": "target_achieved",
        "summary": "自动验收：当前计划步骤与持久化工具证据一致。",
        "unmet_criteria": [],
        "failure_reason": None,
        "evidence": evidence,
        "replannable": False,
        "answer_basis": ["所有当前计划步骤已完成，并引用了真实证据。"],
    }


async def _create_temp_database(settings: Settings) -> tuple[str, str]:
    name = f"taskforge_03b_{uuid.uuid4().hex[:12]}"
    admin_url = make_url(settings.database_url).set(database="postgres")
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await engine.dispose()
    temp_url = make_url(settings.database_url).set(database=name)
    return name, temp_url.render_as_string(hide_password=False)


async def _drop_temp_database(settings: Settings, name: str) -> None:
    admin_url = make_url(settings.database_url).set(database="postgres")
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        await engine.dispose()


def _run_module(module: str, *args: str, database_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    result = subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=_BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{module} {' '.join(args)} failed: {result.stderr[-2000:]}")


async def _create_run(sessions: async_sessionmaker[AsyncSession], objective: str) -> RunFixture:
    async with sessions() as session:
        user = await UserRepository(session).create(
            email=f"verify-{uuid.uuid4().hex}@example.com",
            password_hash="h",
            nickname=None,
        )
        task = Task(user_id=user.id, objective=objective, status="pending")
        session.add(task)
        await session.flush()
        run = ExecutionRun(
            task_id=task.id,
            run_number=1,
            thread_id=f"tf-{task.id}-{uuid.uuid4()}",
            status="pending",
        )
        session.add(run)
        await session.flush()
        await session.commit()
        user_id, task_id, run_id, thread_id = user.id, task.id, run.id, run.thread_id

    async with sessions() as session:
        fence = await ExecutionRunRepository(session).acquire_lease(
            run_id, owner="verify-worker", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()

    started = await RunStateService(sessions).start_run(
        ClaimedRun(run_id=run_id, task_id=task_id, user_id=user_id, fence=fence)
    )
    assert started
    return RunFixture(
        user_id=user_id,
        task_id=task_id,
        run_id=run_id,
        thread_id=thread_id,
        fence=fence,
    )


def _handler(
    *,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    provider: BaseProvider,
    registry: ToolRegistry | None = None,
) -> GraphExecutionHandler:
    return GraphExecutionHandler(
        settings=settings,
        session_factory=sessions,
        checkpoints=checkpoints,
        provider=_VerificationAwareProvider(provider),
        registry=registry or build_default_registry(),
    )


async def _calls(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> list[ToolCall]:
    async with sessions() as session:
        return list(
            (
                await session.execute(
                    select(ToolCall).where(ToolCall.run_id == run_id).order_by(ToolCall.created_at)
                )
            )
            .scalars()
            .all()
        )


async def _steps(
    sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> list[ExecutionStep]:
    async with sessions() as session:
        return list(
            (
                await session.execute(
                    select(ExecutionStep)
                    .where(ExecutionStep.run_id == run_id)
                    .order_by(ExecutionStep.step_index)
                )
            )
            .scalars()
            .all()
        )


async def _events(sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> list[TaskEvent]:
    async with sessions() as session:
        return list(
            (
                await session.execute(
                    select(TaskEvent)
                    .where(TaskEvent.run_id == run_id)
                    .order_by(TaskEvent.sequence_number)
                )
            )
            .scalars()
            .all()
        )


async def _delete_checkpoints(database: Database, thread_id: str) -> None:
    async with database.engine.begin() as connection:
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            await connection.execute(
                text(f"DELETE FROM {table} WHERE thread_id = :thread_id"),  # noqa: S608
                {"thread_id": thread_id},
            )


async def _checkpoint_count(database: Database, thread_id: str) -> int:
    async with database.engine.connect() as connection:
        return int(
            (
                await connection.execute(
                    text("SELECT count(*) FROM checkpoints WHERE thread_id = :thread_id"),
                    {"thread_id": thread_id},
                )
            ).scalar_one()
        )


async def _single_step_and_checkpoint(
    report: AcceptanceReport,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    database: Database,
) -> None:
    fixture = await _create_run(sessions, "计算 1+1")
    usage = TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15)
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]), usage=usage)])
    outcome = await _handler(
        settings=settings, sessions=sessions, checkpoints=checkpoints, provider=provider
    ).run(fixture.context())

    assert outcome.status == "stage_completed" and outcome.failure_reason is None
    assert len(provider.requests) == 1
    steps = await _steps(sessions, fixture.run_id)
    calls = await _calls(sessions, fixture.run_id)
    assert len(steps) == 1 and steps[0].status == "completed"
    assert len(calls) == 1 and calls[0].status == "completed"
    assert calls[0].model_tool_call_id is None
    assert calls[0].logical_call_id.startswith("ptc-")
    events = await _events(sessions, fixture.run_id)
    event_types = [event.event_type for event in events]
    assert "plan_created" in event_types and "step_completed" in event_types
    assert "run_completed" not in event_types and "run_failed" not in event_types
    assert await _checkpoint_count(database, fixture.thread_id) >= 1
    report.ok("graph: single-step plan, tool audit and PostgreSQL checkpoint persisted")

    async with sessions() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
        task = await session.get(Task, fixture.task_id)
    assert run is not None and run.status == "running"
    assert task is not None and task.status == "running" and task.final_answer is None
    report.ok("graph: Run/Task remain running; unverified stage is not written as success")


async def _plan_reuse_after_checkpoint_loss(
    report: AcceptanceReport,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    database: Database,
) -> None:
    fixture = await _create_run(sessions, "计划复用")
    first = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    outcome = await _handler(
        settings=settings, sessions=sessions, checkpoints=checkpoints, provider=first
    ).run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None
    assert len(await _calls(sessions, fixture.run_id)) == 1

    await _delete_checkpoints(database, fixture.thread_id)
    second = FakeProvider([])
    repeated = await _handler(
        settings=settings, sessions=sessions, checkpoints=checkpoints, provider=second
    ).run(fixture.context())
    assert repeated.status == "stage_completed" and repeated.failure_reason is None
    assert second.requests == []
    assert len(await _calls(sessions, fixture.run_id)) == 1
    report.ok("graph: persisted plan reused after checkpoint loss without a second LLM call")


async def _completed_tool_reuse(
    report: AcceptanceReport,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
    database: Database,
) -> None:
    clock_calls = 0
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    def clock() -> datetime:
        nonlocal clock_calls
        clock_calls += 1
        return fixed

    registry = ToolRegistry([CurrentTimeTool(clock=clock)])
    fixture = await _create_run(sessions, "工具结果复用")
    provider = FakeProvider(
        [
            _response(
                _plan_payload(
                    [
                        _step_payload(
                            "now",
                            tool_name="get_current_time",
                            tool_args={"timezone": "UTC"},
                        )
                    ]
                )
            )
        ]
    )
    first = await _handler(
        settings=settings,
        sessions=sessions,
        checkpoints=checkpoints,
        provider=provider,
        registry=registry,
    ).run(fixture.context())
    assert first.status == "stage_completed" and first.failure_reason is None
    assert clock_calls == 1

    await _delete_checkpoints(database, fixture.thread_id)
    async with sessions() as session:
        await session.execute(
            update(ExecutionStep)
            .where(ExecutionStep.run_id == fixture.run_id)
            .values(status="running", completed_at=None)
        )
        await session.commit()

    second = FakeProvider([])
    repeated = await _handler(
        settings=settings,
        sessions=sessions,
        checkpoints=checkpoints,
        provider=second,
        registry=registry,
    ).run(fixture.context())
    assert repeated.status == "stage_completed" and repeated.failure_reason is None
    assert second.requests == []
    assert clock_calls == 1
    calls = await _calls(sessions, fixture.run_id)
    assert len(calls) == 1 and calls[0].status == "completed"
    assert (await _steps(sessions, fixture.run_id))[0].status == "completed"
    report.ok("graph: completed tool reused without re-execution (no duplicate side effect)")


async def _invalid_plan_and_failure_propagation(
    report: AcceptanceReport,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
) -> None:
    fixture = await _create_run(sessions, "非法计划")
    provider = FakeProvider(
        [
            _response(_plan_payload([_step_payload("ghost", tool_name="ghost_tool")])),
            _response(_plan_payload([_step_payload("calc")])),
        ]
    )
    outcome = await _handler(
        settings=settings, sessions=sessions, checkpoints=checkpoints, provider=provider
    ).run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None
    assert len(provider.requests) == 2
    steps = await _steps(sessions, fixture.run_id)
    assert [step.logical_id for step in steps] == ["calc"]
    report.ok("graph: invalid plan rejected before execution; valid retry executed")

    fixture = await _create_run(sessions, "失败传播")
    provider = FakeProvider(
        [
            _response(
                _plan_payload(
                    [
                        _step_payload("one", tool_args={"expression": "1/0"}),
                        _step_payload("two", depends_on=["one"]),
                    ]
                )
            )
        ]
    )
    outcome = await _handler(
        settings=settings.model_copy(update={"max_replans": 0}),
        sessions=sessions,
        checkpoints=checkpoints,
        provider=provider,
    ).run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is not None
    steps = await _steps(sessions, fixture.run_id)
    assert steps[0].status == "failed" and steps[1].status == "skipped"
    assert len(await _calls(sessions, fixture.run_id)) == 1
    report.ok("graph: failed step propagates skip and stops with an explicit reason")


async def _generation_takeover(
    report: AcceptanceReport,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
) -> None:
    fixture = await _create_run(sessions, "代际接管")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    handler = _handler(
        settings=settings, sessions=sessions, checkpoints=checkpoints, provider=provider
    )
    first = await handler.run(fixture.context())
    assert first.status == "stage_completed" and first.failure_reason is None

    async with sessions() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET lease_expires_at = clock_timestamp() "
                "- interval '5 seconds' WHERE id = :id"
            ),
            {"id": fixture.run_id},
        )
        await session.commit()
    async with sessions() as session:
        takeover = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="new-worker", ttl_seconds=60
        )
        assert takeover is not None
        await session.commit()

    try:
        await handler.run(fixture.context())
    except LeaseLostError:
        pass
    else:
        raise AssertionError("旧 generation 必须被拒绝")

    resumed = await handler.run(fixture.context(fence=takeover))
    assert resumed.status == "stage_completed" and resumed.failure_reason is None
    assert len(await _calls(sessions, fixture.run_id)) == 1
    async with sessions() as session:
        run = await session.get(ExecutionRun, fixture.run_id)
    assert run is not None and run.status == "running"
    assert run.lease_generation == takeover.generation
    report.ok("graph: new generation resumes checkpoint; old generation is fenced")


async def _usage_semantics(
    report: AcceptanceReport,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
) -> None:
    fixture = await _create_run(sessions, "Usage 语义")
    provider = FakeProvider([_response(_plan_payload([_step_payload("calc")]))])
    outcome = await _handler(
        settings=settings, sessions=sessions, checkpoints=checkpoints, provider=provider
    ).run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None

    reader = CheckpointManager(settings)
    await reader.start()
    try:
        saver = reader.fenced(
            run_id=fixture.run_id,
            thread_id=fixture.thread_id,
            fence=fixture.fence,
        )
        checkpoint = await saver.aget_tuple({"configurable": {"thread_id": fixture.thread_id}})
        assert checkpoint is not None
        state = checkpoint.checkpoint["channel_values"]
        usage = state["token_usage"]
        assert usage["input_tokens"] is None
        assert usage["usage_reported"] is False
        assert usage["calls_with_usage"] == 1
        assert usage["calls_without_usage"] == 1
        assert state["stage_outcome"] == "verified"
        assert state["status"] == "running"
    finally:
        await reader.close()
    report.ok("checkpoint: missing Usage stays unknown (not zero) across serialization")


async def main() -> int:
    base_settings = Settings()
    report = AcceptanceReport()
    temp_name: str | None = None
    database: Database | None = None
    checkpoints: CheckpointManager | None = None
    try:
        temp_name, temp_url = await _create_temp_database(base_settings)
        print(f"INFO temporary database created: {temp_name}")
        _run_module("alembic", "upgrade", "head", database_url=temp_url)
        print("INFO migrations applied to temporary database")
        _run_module("app.agent.checkpoint_cli", "setup", database_url=temp_url)

        settings = base_settings.model_copy(
            update={
                "database_url": temp_url,
                "checkpoint_pool_min_size": 1,
                "checkpoint_pool_max_size": 4,
                "checkpoint_lock_timeout_seconds": 5,
                "checkpoint_statement_timeout_seconds": 30,
                "runtime_enabled": False,
            }
        )
        database = Database(settings)
        await database.check()
        async with database.engine.connect() as connection:
            version = (await connection.execute(text("show server_version"))).scalar_one()
        report.ok(f"database: PostgreSQL reachable, version={version}")

        checkpoints = CheckpointManager(settings)
        await checkpoints.start()
        sessions = database.session_factory

        await _single_step_and_checkpoint(report, settings, sessions, checkpoints, database)
        await _plan_reuse_after_checkpoint_loss(report, settings, sessions, checkpoints, database)
        await _completed_tool_reuse(report, settings, sessions, checkpoints, database)
        await _invalid_plan_and_failure_propagation(report, settings, sessions, checkpoints)
        await _generation_takeover(report, settings, sessions, checkpoints)
        await _usage_semantics(report, settings, sessions, checkpoints)
        report.ok(f"acceptance checks passed: {len(report.checks)}")
        return 0
    except Exception as exc:  # noqa: BLE001 - 验收脚本必须清晰失败
        print(f"FAIL {type(exc).__name__}: {exc}")
        return 1
    finally:
        if checkpoints is not None:
            await checkpoints.close()
        if database is not None:
            await database.dispose()
        if temp_name is not None:
            await _drop_temp_database(base_settings, temp_name)
            print(f"INFO temporary database dropped: {temp_name}")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
