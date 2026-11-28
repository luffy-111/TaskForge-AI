"""Batch 03-C 真实 PostgreSQL 16 验收脚本（不调用真实模型）。

安全边界：
    1. 在现有 PostgreSQL 实例中创建唯一命名的临时数据库并执行迁移；
    2. 所有验收数据只存在于临时数据库，结束后删除；
    3. 不 TRUNCATE、不修改 taskforge 库；不访问网络、不消耗千问余额；
    4. FakeProvider / FakeTransport 驱动真实 LangGraph、工具、预算与 Checkpoint。

用法：
    uv run python scripts/verify_batch03c_verification.py
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    _selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if _selector_policy is not None:
        asyncio.set_event_loop_policy(_selector_policy())

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from pydantic import SecretStr  # noqa: E402
from scripts.verify_batch03b_agent_graph import (  # noqa: E402
    AcceptanceReport,
    RunFixture,
    _calls,
    _create_run,
    _create_temp_database,
    _drop_temp_database,
    _events,
    _handler,
    _plan_payload,
    _response,
    _run_module,
    _step_payload,
    _steps,
)
from sqlalchemy import func, select, text  # noqa: E402

from app.agent.budget import (  # noqa: E402
    BUDGET_INIT_EVENT,
    LLM_RESERVED_EVENT,
    GraphLimits,
    RunBudgetGuard,
)
from app.agent.checkpoint import CheckpointManager  # noqa: E402
from app.agent.errors import LeaseLostError  # noqa: E402
from app.agent.plan import ExecutionPlan  # noqa: E402
from app.agent.plan_store import PlanIdentity, PlanStore  # noqa: E402
from app.agent.semantic_verifier import (  # noqa: E402
    SemanticVerificationError,
    SemanticVerifier,
)
from app.agent.verification import DeterministicVerifier  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.database import Database  # noqa: E402
from app.core.execution_errors import (  # noqa: E402
    BudgetExceededError,
    DeadlineExceededError,
)
from app.models.task_event import TaskEvent  # noqa: E402
from app.providers.fake import (  # noqa: E402
    FakeProtocolAdapter,
    FakeProvider,
    FakeTransport,
    fake_payload,
)
from app.providers.qwen import QwenProvider  # noqa: E402
from app.providers.schemas import (  # noqa: E402
    ChatMessage,
    LLMRequest,
    ModelCapabilities,
    TokenUsage,
)
from app.repositories.execution_run import ExecutionRunRepository  # noqa: E402
from app.services.tool_execution import (  # noqa: E402
    PlannedToolCall,
    ToolExecutionContext,
    ToolExecutionService,
)
from app.tools.registry import build_default_registry  # noqa: E402


def _limits(**overrides: int) -> GraphLimits:
    base: dict[str, int] = {
        "max_steps": 50,
        "max_llm_calls": 30,
        "max_tool_calls": 100,
        "max_tool_calls_per_step": 10,
        "max_tokens": 100_000,
        "max_replans": 3,
        "max_time_seconds": 1800,
        "graph_recursion_limit": 256,
        "step_timeout_seconds": 30.0,
    }
    base.update(overrides)
    return GraphLimits(**base)  # type: ignore[arg-type]


def _identity(fixture: RunFixture) -> PlanIdentity:
    return PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=fixture.fence,
    )


async def _count_events(sessions, run_id: uuid.UUID, event_type: str) -> int:
    async with sessions() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(TaskEvent)
                    .where(
                        TaskEvent.run_id == run_id,
                        TaskEvent.event_type == event_type,
                    )
                )
            ).scalar_one()
        )


async def _persist_single_step(
    sessions, fixture: RunFixture, *, expression: str = "1+1"
) -> tuple[ExecutionPlan, Any, Any, Any]:
    identity = _identity(fixture)
    store = PlanStore(sessions)
    plan = ExecutionPlan.model_validate(
        _plan_payload([_step_payload("calc", tool_args={"expression": expression})])
    )
    await store.persist_plan(identity, plan, plan_version=1)
    selection = await store.claim_next_step(identity, plan_version=1)
    assert selection.step is not None
    service = ToolExecutionService(session_factory=sessions, registry=build_default_registry())
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id=selection.step.logical_id,
        step_id=selection.step.id,
        plan_version=1,
    )
    prepared = await service.prepare_call(
        PlannedToolCall(
            logical_call_id=f"ptc-{fixture.run_id}-1-calc",
            tool_name="calculator",
            arguments={"expression": expression},
        ),
        context=context,
        fence=fixture.fence,
    )
    response = await service.execute_prepared(prepared, context=context, fence=fixture.fence)
    await store.mark_step_completed(
        identity,
        selection.step.id,
        output_data={
            "tool_call_id": str(response.tool_call_id),
            "tool_name": response.tool_name,
            "outcome": response.outcome,
            "attempt_number": response.attempt_number,
            "data": response.data,
        },
    )
    return plan, selection.step, response, store


async def _check_budget(report: AcceptanceReport, sessions) -> None:
    fixture = await _create_run(sessions, "budget deadline")
    guard = RunBudgetGuard(session_factory=sessions, identity=_identity(fixture), limits=_limits())
    deadline = await guard.initialize()
    takeover = RunBudgetGuard(
        session_factory=sessions, identity=_identity(fixture), limits=_limits()
    )
    assert await takeover.deadline() == deadline
    assert await _count_events(sessions, fixture.run_id, BUDGET_INIT_EVENT) == 1
    permit = await guard.before_attempt("planner", 5.0)
    await guard.after_attempt(
        permit,
        TokenUsage(input_tokens=3, output_tokens=2, total_tokens=5),
    )
    snapshot = await takeover.snapshot()
    assert snapshot.llm_attempts_reserved == 1
    assert snapshot.llm_attempts_confirmed == 1
    assert snapshot.token_usage.total_tokens == 5
    report.ok("budget: deadline initialized once; attempts/usage persist across a new guard")


async def _check_attempt_cap(report: AcceptanceReport, sessions) -> None:
    fixture = await _create_run(sessions, "attempt cap")
    guard = RunBudgetGuard(session_factory=sessions, identity=_identity(fixture), limits=_limits())
    permits = [await guard.before_attempt("planner", 5.0) for _ in range(30)]
    assert [permit.attempt_number for permit in permits] == list(range(1, 31))
    try:
        await guard.before_attempt("planner", 5.0)
    except BudgetExceededError:
        pass
    else:
        raise AssertionError("第 31 次 LLM 尝试必须被拒绝")
    assert await _count_events(sessions, fixture.run_id, LLM_RESERVED_EVENT) == 30
    report.ok("budget: 30 LLM attempts allowed; the 31st is rejected without a new reservation")


async def _check_concurrent_last_slot(report: AcceptanceReport, sessions) -> None:
    fixture = await _create_run(sessions, "concurrent slot")
    guards = [
        RunBudgetGuard(
            session_factory=sessions,
            identity=_identity(fixture),
            limits=_limits(max_llm_calls=1),
        )
        for _ in range(2)
    ]
    results = await asyncio.gather(
        *(guard.before_attempt("planner", 5.0) for guard in guards),
        return_exceptions=True,
    )
    permits = [item for item in results if not isinstance(item, BaseException)]
    errors = [item for item in results if isinstance(item, BaseException)]
    assert len(permits) == 1 and len(errors) == 1
    assert isinstance(errors[0], BudgetExceededError)
    assert await _count_events(sessions, fixture.run_id, LLM_RESERVED_EVENT) == 1
    report.ok("budget: concurrent last-slot reservation is serialized by the Run row lock")


async def _check_generation_takeover(report: AcceptanceReport, sessions) -> None:
    fixture = await _create_run(sessions, "generation takeover")
    guard = RunBudgetGuard(session_factory=sessions, identity=_identity(fixture), limits=_limits())
    deadline = await guard.initialize()
    permit = await guard.before_attempt("planner", 5.0)
    await guard.after_attempt(permit, TokenUsage.unreported())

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
        fence = await ExecutionRunRepository(session).acquire_lease(
            fixture.run_id, owner="verify-new-worker", ttl_seconds=60
        )
        assert fence is not None
        await session.commit()

    new_identity = PlanIdentity(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        fence=fence,
    )
    new_guard = RunBudgetGuard(session_factory=sessions, identity=new_identity, limits=_limits())
    assert await new_guard.deadline() == deadline
    assert (await new_guard.snapshot()).llm_attempts_reserved == 1
    next_permit = await new_guard.before_attempt("planner", 5.0)
    assert next_permit.attempt_number == 2
    try:
        await guard.before_attempt("planner", 5.0)
    except LeaseLostError:
        pass
    else:
        raise AssertionError("旧 generation 必须被 fence 拒绝")
    assert await _count_events(sessions, fixture.run_id, BUDGET_INIT_EVENT) == 1
    report.ok("budget: generation takeover keeps deadline/attempts; stale fence is rejected")


async def _check_provider_guard(report: AcceptanceReport, sessions) -> None:
    fixture = await _create_run(sessions, "provider guard")
    guard = RunBudgetGuard(session_factory=sessions, identity=_identity(fixture), limits=_limits())
    transport = FakeTransport(
        [fake_payload(content="ok", usage={"input_tokens": 1, "output_tokens": 1})] * 30
    )
    client = transport.client()
    provider = QwenProvider(
        adapter=FakeProtocolAdapter(),
        api_key=SecretStr("verify-key-not-real"),
        base_url="https://example.invalid/v1",
        chat_path="/chat/completions",
        model="verify-model",
        capabilities=ModelCapabilities(tool_calling=True),
        timeout_seconds=5.0,
        max_retries=0,
        max_output_tokens=256,
        http_client=client,
    )
    try:
        llm_request = LLMRequest(messages=[ChatMessage(role="user", content="ping")])
        for _ in range(30):
            await provider.chat_completion(llm_request, attempt_guard=guard.view("planner"))
        try:
            await provider.chat_completion(llm_request, attempt_guard=guard.view("planner"))
        except BudgetExceededError:
            pass
        else:
            raise AssertionError("预算耗尽后不得发送第 31 次 HTTP 请求")
        assert len(transport.requests) == 30
    finally:
        await provider.aclose()
        await client.aclose()
    report.ok("provider: every real HTTP attempt reserves budget; the 31st is never sent")


async def _check_deadline(report: AcceptanceReport, sessions) -> None:
    fixture = await _create_run(sessions, "deadline")
    async with sessions() as session:
        await session.execute(
            text(
                "UPDATE execution_runs SET started_at = clock_timestamp() "
                "- interval '10 seconds' WHERE id = :id"
            ),
            {"id": fixture.run_id},
        )
        await session.commit()
    guard = RunBudgetGuard(
        session_factory=sessions,
        identity=_identity(fixture),
        limits=_limits(max_time_seconds=1),
    )
    try:
        await guard.before_attempt("planner", 5.0)
    except DeadlineExceededError:
        pass
    else:
        raise AssertionError("截止时间之后不得发起新的模型请求")
    assert await _count_events(sessions, fixture.run_id, LLM_RESERVED_EVENT) == 0
    assert (await guard.snapshot()).deadline_exceeded is True
    report.ok("deadline: persisted clock blocks a new attempt before any reservation")


async def _check_usage_semantics(report: AcceptanceReport, sessions) -> None:
    fixture = await _create_run(sessions, "usage semantics")
    guard = RunBudgetGuard(session_factory=sessions, identity=_identity(fixture), limits=_limits())
    known = await guard.before_attempt("planner", 5.0)
    await guard.after_attempt(known, TokenUsage(input_tokens=3, output_tokens=2, total_tokens=5))
    unknown = await guard.before_attempt("verifier", 5.0)
    await guard.after_attempt(unknown, TokenUsage.unreported())

    snapshot = await guard.snapshot()
    usage = snapshot.token_usage
    assert snapshot.llm_attempts_reserved == 2
    assert snapshot.llm_attempts_confirmed == 2
    assert usage.calls_with_usage == 1
    assert usage.calls_without_usage == 1
    assert usage.usage_reported is False
    assert usage.input_tokens is None
    assert usage.total_tokens is None
    report.ok("usage: known/unknown calls are distinct; no zero fabrication or double count")


async def _check_semantic_evidence(report: AcceptanceReport, sessions) -> None:
    fixture = await _create_run(sessions, "semantic evidence")
    _plan, step, _response_obj, _store = await _persist_single_step(sessions, fixture)
    deterministic = await DeterministicVerifier(sessions).verify(_identity(fixture))
    assert deterministic.data_passed is True
    tool_result_id = deterministic.catalog.to_prompt()["tool_results"][0]["id"]
    payload = {
        "status": "target_achieved",
        "summary": "目标达成",
        "unmet_criteria": [],
        "failure_reason": None,
        "evidence": [
            {"kind": "step", "id": str(step.id)},
            {"kind": "tool_result", "id": tool_result_id},
        ],
        "replannable": False,
        "answer_basis": ["工具结果可验证"],
    }
    semantic = await SemanticVerifier(FakeProvider([_response(payload)])).verify(
        facts=deterministic.facts, catalog=deterministic.catalog
    )
    assert semantic.output.status == "target_achieved"

    fabricated = {
        **payload,
        "evidence": [{"kind": "step", "id": str(uuid.uuid4())}],
    }
    try:
        await SemanticVerifier(FakeProvider([_response(fabricated)])).verify(
            facts=deterministic.facts, catalog=deterministic.catalog
        )
    except SemanticVerificationError as exc:
        assert "invalid_evidence" in str(exc)
    else:
        raise AssertionError("虚构证据必须被拒绝")
    report.ok(
        "verifier: deterministic facts + server-validated semantic evidence; "
        "fabrication rejected"
    )


async def _check_replan_persistence(report: AcceptanceReport, sessions) -> None:
    fixture = await _create_run(sessions, "replan persistence")
    identity = _identity(fixture)
    store = PlanStore(sessions)
    plan = ExecutionPlan.model_validate(
        _plan_payload([_step_payload("done"), _step_payload("pending")])
    )
    await store.persist_plan(identity, plan, plan_version=1)
    selection = await store.claim_next_step(identity, plan_version=1)
    assert selection.step is not None and selection.step.logical_id == "done"
    service = ToolExecutionService(session_factory=sessions, registry=build_default_registry())
    context = ToolExecutionContext(
        task_id=fixture.task_id,
        run_id=fixture.run_id,
        user_id=fixture.user_id,
        step_logical_id="done",
        step_id=selection.step.id,
        plan_version=1,
    )
    prepared = await service.prepare_call(
        PlannedToolCall(
            logical_call_id=f"ptc-{fixture.run_id}-1-done",
            tool_name="calculator",
            arguments={"expression": "1+1"},
        ),
        context=context,
        fence=fixture.fence,
    )
    response = await service.execute_prepared(prepared, context=context, fence=fixture.fence)
    await store.mark_step_completed(
        identity,
        selection.step.id,
        output_data={
            "tool_call_id": str(response.tool_call_id),
            "tool_name": response.tool_name,
            "outcome": response.outcome,
            "attempt_number": response.attempt_number,
            "data": response.data,
        },
    )
    await store.persist_replan(
        identity,
        ExecutionPlan.model_validate(_plan_payload([_step_payload("fixed")])),
        plan_version=2,
        previous_version=1,
    )
    old = {step.logical_id: step for step in await store.load_steps(identity, plan_version=1)}
    assert old["done"].status == "completed"
    assert old["pending"].status == "skipped"
    assert old["pending"].error_message == "superseded_by_replan"
    assert [step.logical_id for step in await store.load_steps(identity, plan_version=2)] == [
        "fixed"
    ]
    report.ok("replan: version advances atomically; completed evidence kept; pending superseded")


async def _check_graph_replan(
    report: AcceptanceReport,
    settings: Settings,
    sessions,
    checkpoints: CheckpointManager,
) -> None:
    fixture = await _create_run(sessions, "graph replan")
    provider = FakeProvider(
        [
            _response(_plan_payload([_step_payload("bad", tool_args={"expression": "1/0"})])),
            _response(_plan_payload([_step_payload("fixed")])),
        ]
    )
    outcome = await _handler(
        settings=settings, sessions=sessions, checkpoints=checkpoints, provider=provider
    ).run(fixture.context())
    assert outcome.status == "stage_completed" and outcome.failure_reason is None
    steps = await _steps(sessions, fixture.run_id)
    assert {step.plan_version for step in steps} == {1, 2}
    assert any(step.status == "failed" for step in steps)
    assert any(step.plan_version == 2 and step.status == "completed" for step in steps)
    assert len(await _calls(sessions, fixture.run_id)) == 2
    event_types = [event.event_type for event in await _events(sessions, fixture.run_id)]
    assert event_types.count("replan_started") == 1
    assert "run_completed" not in event_types and "run_failed" not in event_types
    report.ok("graph: verified success after one bounded replan; Run/Task stay non-terminal")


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

        await _check_budget(report, sessions)
        await _check_attempt_cap(report, sessions)
        await _check_concurrent_last_slot(report, sessions)
        await _check_generation_takeover(report, sessions)
        await _check_provider_guard(report, sessions)
        await _check_deadline(report, sessions)
        await _check_usage_semantics(report, sessions)
        await _check_semantic_evidence(report, sessions)
        await _check_replan_persistence(report, sessions)
        await _check_graph_replan(report, settings, sessions, checkpoints)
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
