"""P-FR-02: real Runtime + real RunBudgetGuard + acceptance ledger, local HTTP."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from pydantic import SecretStr
from scripts.acceptance_04d3.handler import AcceptanceExecutionHandler
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.local_qwen import LocalQwenServer
from scripts.acceptance_04d3.policy import ESTIMATED_AUTHORIZED
from scripts.acceptance_04d3.provider import AcceptanceBudgetedProvider
from scripts.acceptance_04d3.transport import AuditedTransport
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.acceptance_04d3.support import make_policy
from tests.conftest import make_settings
from tests.integration.test_agent_graph_db import _calls, _create_run

from app.agent.checkpoint import CheckpointManager
from app.agent.runtime import GraphExecutionHandler
from app.core.config import Settings
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.providers.factory import build_provider
from app.services.finalization import FinalizationService
from app.tools.registry import build_default_registry

SYNTHETIC_KEY = "synthetic-acceptance-key-do-not-log"
MODEL = "qwen3.7-plus"
CHAT_PATH = "/chat/completions"


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture
def graph_settings(migrated_db: str) -> Settings:
    return make_settings(
        migrated_db,
        checkpoint_pool_min_size=1,
        checkpoint_pool_max_size=4,
        checkpoint_lock_timeout_seconds=2,
        checkpoint_statement_timeout_seconds=10,
        step_timeout_seconds=30,
        max_llm_calls=6,
        max_tokens=20_000,
        qwen_max_output_tokens=512,
        qwen_max_retries=0,
    )


@pytest_asyncio.fixture
async def checkpoint_manager(
    graph_settings: Settings, checkpoint_ready: str
) -> AsyncIterator[CheckpointManager]:
    manager = CheckpointManager(graph_settings)
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


async def _count_events(
    session_factory: async_sessionmaker[AsyncSession], run_id: Any, event_type: str
) -> int:
    async with session_factory() as session:
        value = (
            await session.execute(
                select(func.count())
                .select_from(TaskEvent)
                .where(TaskEvent.run_id == run_id, TaskEvent.event_type == event_type)
            )
        ).scalar_one()
    return int(value)


async def _run_stack(
    *,
    tmp_path: Path,
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
    server: LocalQwenServer,
    max_retries: int = 0,
    task_attempt_limit: int = 6,
):
    base_url = server.start()
    settings = graph_settings.model_copy(
        update={
            "qwen_enabled": True,
            "qwen_api_protocol": "openai_compatible",
            "qwen_base_url": base_url,
            "qwen_chat_path": CHAT_PATH,
            "qwen_api_key": SecretStr(SYNTHETIC_KEY),
            "qwen_model": MODEL,
            "qwen_tool_calling": True,
            "qwen_parallel_tool_calls": False,
            "qwen_max_output_tokens": 512,
            "qwen_timeout_seconds": 10.0,
            "qwen_max_retries": max_retries,
            "max_llm_calls": 6,
            "max_tokens": 20_000,
        }
    )
    ledger = AcceptanceLedger.initialize(
        tmp_path / "ledger.sqlite",
        make_policy(
            batch_id="p-fr-02",
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
            task_attempt_limit=task_attempt_limit,
        ),
    )
    client = httpx.AsyncClient(
        transport=AuditedTransport(httpx.AsyncHTTPTransport(), ledger=ledger),
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(10.0),
    )
    inner = build_provider(settings, http_client=client, sleep=_no_sleep)
    provider = AcceptanceBudgetedProvider(
        inner,
        ledger=ledger,
        allowed_model=MODEL,
        allowed_url=base_url + CHAT_PATH,
        allowed_path=CHAT_PATH,
    )
    handler = AcceptanceExecutionHandler(
        GraphExecutionHandler(
            settings=settings,
            session_factory=session_factory,
            checkpoints=checkpoint_manager,
            provider=provider,
            registry=build_default_registry(),
        ),
        batch_id="p-fr-02",
    )
    fixture = await _create_run(session_factory, objective="P-FR-02 鑱斿悎楠屾敹")
    return settings, ledger, client, provider, handler, fixture


async def _close(
    client: httpx.AsyncClient, ledger: AcceptanceLedger, server: LocalQwenServer
) -> None:
    await client.aclose()
    ledger.close()
    server.stop()


@pytest.mark.asyncio
async def test_pfr02_normal_runtime_counts_match_all_layers(
    tmp_path: Path,
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    server = LocalQwenServer()
    _settings, ledger, client, _provider, handler, fixture = await _run_stack(
        tmp_path=tmp_path,
        graph_settings=graph_settings,
        checkpoint_manager=checkpoint_manager,
        session_factory=session_factory,
        server=server,
    )
    try:
        outcome = await handler.run(fixture.context())
        assert outcome.stage_outcome == "verified"
        finalized = await FinalizationService(session_factory).finalize_outcome(
            fixture.context(), outcome
        )
        assert finalized.status == "committed"

        async with session_factory() as session:
            task = await session.get(Task, fixture.task_id)
        assert task is not None and task.status == "completed"
        assert task.final_answer is not None and "5187" in task.final_answer

        calls = await _calls(session_factory, fixture.run_id)
        assert [call.tool_name for call in calls] == ["calculator"]
        metrics = ledger.metrics()
        assert metrics.reserved_attempts == 2
        assert metrics.transport_started_attempts == 2
        assert metrics.usage_confirmed_attempts == 2
        assert metrics.batch_status == "open"
        assert server.request_count == 2
        assert [item["verifier"] for item in server.requests] == [False, True]
        assert await _count_events(session_factory, fixture.run_id, "llm_attempt_reserved") == 2
    finally:
        await _close(client, ledger, server)


@pytest.mark.asyncio
async def test_pfr02_internal_retries_count_in_both_budgets(
    tmp_path: Path,
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    server = LocalQwenServer(fail_first=1)
    _settings, ledger, client, _provider, handler, fixture = await _run_stack(
        tmp_path=tmp_path,
        graph_settings=graph_settings,
        checkpoint_manager=checkpoint_manager,
        session_factory=session_factory,
        server=server,
        max_retries=2,
    )
    try:
        outcome = await handler.run(fixture.context())
        assert outcome.stage_outcome == "verified"
        metrics = ledger.metrics()
        assert server.request_count == 3
        assert metrics.reserved_attempts == 3
        assert metrics.transport_started_attempts == 3
        assert metrics.usage_confirmed_attempts == 2
        assert await _count_events(session_factory, fixture.run_id, "llm_attempt_reserved") == 3
        assert [item["verifier"] for item in server.requests] == [False, False, True]
    finally:
        await _close(client, ledger, server)


@pytest.mark.asyncio
async def test_pfr02_independent_rejection_sends_no_second_http(
    tmp_path: Path,
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    server = LocalQwenServer(fail_first=1)
    _settings, ledger, client, _provider, handler, fixture = await _run_stack(
        tmp_path=tmp_path,
        graph_settings=graph_settings,
        checkpoint_manager=checkpoint_manager,
        session_factory=session_factory,
        server=server,
        max_retries=2,
        task_attempt_limit=1,
    )
    try:
        outcome = await handler.run(fixture.context())
        assert outcome.stage_outcome == "budget_exhausted"
        finalized = await FinalizationService(session_factory).finalize_outcome(
            fixture.context(), outcome
        )
        assert finalized.status == "committed"
        async with session_factory() as session:
            task = await session.get(Task, fixture.task_id)
            run = await session.get(ExecutionRun, fixture.run_id)
        assert task is not None and task.status == "failed"
        assert task.final_answer is None
        assert run is not None and run.replan_count == 0
        assert server.request_count == 1
        assert ledger.metrics().reserved_attempts == 1
        assert ledger.metrics().transport_started_attempts == 1
        assert await _count_events(session_factory, fixture.run_id, "llm_attempt_reserved") == 1
    finally:
        await _close(client, ledger, server)


@pytest.mark.asyncio
async def test_pfr02_401_is_not_retried_and_counted_as_http_response(
    tmp_path: Path,
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    server = LocalQwenServer(fail_first=1, fail_status=401)
    _settings, ledger, client, _provider, handler, fixture = await _run_stack(
        tmp_path=tmp_path,
        graph_settings=graph_settings,
        checkpoint_manager=checkpoint_manager,
        session_factory=session_factory,
        server=server,
        max_retries=0,
    )
    try:
        outcome = await handler.run(fixture.context())
        assert outcome.stage_outcome == "execution_blocked"
        finalized = await FinalizationService(session_factory).finalize_outcome(
            fixture.context(), outcome
        )
        assert finalized.status == "committed"
        async with session_factory() as session:
            task = await session.get(Task, fixture.task_id)
        assert task is not None and task.status == "failed"
        assert task.final_answer is None
        assert server.request_count == 1
        metrics = ledger.metrics()
        assert metrics.reserved_attempts == 1
        assert metrics.transport_started_attempts == 1
        assert metrics.http_responses_received == 1
        assert metrics.usage_confirmed_attempts == 0
        assert metrics.batch_status == "stopped"
    finally:
        await _close(client, ledger, server)


@pytest.mark.asyncio
async def test_pfr02_missing_usage_stops_before_verifier(
    tmp_path: Path,
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    server = LocalQwenServer(missing_usage_for="planner")
    _settings, ledger, client, _provider, handler, fixture = await _run_stack(
        tmp_path=tmp_path,
        graph_settings=graph_settings,
        checkpoint_manager=checkpoint_manager,
        session_factory=session_factory,
        server=server,
    )
    try:
        outcome = await handler.run(fixture.context())
        assert outcome.stage_outcome == "budget_exhausted"
        finalized = await FinalizationService(session_factory).finalize_outcome(
            fixture.context(), outcome
        )
        assert finalized.status == "committed"
        async with session_factory() as session:
            task = await session.get(Task, fixture.task_id)
        assert task is not None and task.status == "failed"
        assert server.request_count == 1
        assert ledger.metrics().batch_status == "stopped"
        assert ledger.metrics().reserved_attempts == 1
    finally:
        await _close(client, ledger, server)


@pytest.mark.asyncio
async def test_pfr02_reopening_ledger_keeps_counts(
    tmp_path: Path,
    graph_settings: Settings,
    checkpoint_manager: CheckpointManager,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    server = LocalQwenServer()
    _settings, ledger, client, _provider, handler, fixture = await _run_stack(
        tmp_path=tmp_path,
        graph_settings=graph_settings,
        checkpoint_manager=checkpoint_manager,
        session_factory=session_factory,
        server=server,
    )
    try:
        outcome = await handler.run(fixture.context())
        assert outcome.stage_outcome == "verified"
        before = ledger.metrics()
        ledger.close()
        reopened = AcceptanceLedger.open_existing(tmp_path / "ledger.sqlite", "p-fr-02")
        try:
            after = reopened.metrics()
            assert after.reserved_attempts == before.reserved_attempts == 2
            assert after.usage_confirmed_attempts == 2
            assert after.batch_remaining_attempts == 28
        finally:
            reopened.close()
    finally:
        await client.aclose()
        server.stop()
