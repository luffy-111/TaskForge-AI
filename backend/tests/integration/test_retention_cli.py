"""C-D maintenance retention CLI (real PostgreSQL, Dry Run/Apply)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.maintenance import EXIT_OK, EXIT_PARTIAL, _validated_args, run_command
from app.core.config import Settings
from app.models.execution_run import ExecutionRun
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall
from tests.integration.test_retention_db import _seed_run


@pytest.mark.asyncio
async def test_cli_retention_events_dry_run_then_apply(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    _, _, run_id, _ = await _seed_run(session_factory, age_days=91, events=2)
    dry = _validated_args(["retention", "events"])
    code, payload = await run_command(dry, settings)
    assert code == EXIT_OK
    assert payload["mode"] == "dry_run"
    assert payload["stats"]["deleted"] == 0
    assert payload["duration_ms"] >= 0
    async with session_factory() as session:
        assert (
            await session.execute(
                select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == run_id)
            )
        ).scalar_one() == 2

    applied = _validated_args(["retention", "events", "--apply", "--max-batches", "5"])
    code, payload = await run_command(applied, settings)
    assert code == EXIT_OK
    assert payload["stats"]["deleted"] >= 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        count = (
            await session.execute(
                select(func.count()).select_from(TaskEvent).where(TaskEvent.run_id == run_id)
            )
        ).scalar_one()
    assert run is not None and run.event_history_floor == 3
    assert count == 0
    assert "password" not in json.dumps(payload).lower()


@pytest.mark.asyncio
async def test_cli_retention_tool_logs_preserves_approval_and_is_idempotent(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    _, _, run_id, _ = await _seed_run(session_factory, age_days=91, tools=1, approval_linked=1)
    args = _validated_args(["retention", "tool-logs", "--apply", "--batch-size", "5"])
    code, payload = await run_command(args, settings)
    assert code == EXIT_OK
    assert payload["stats"]["deleted"] >= 1
    async with session_factory() as session:
        run = await session.get(ExecutionRun, run_id)
        remaining = (
            await session.execute(
                select(func.count()).select_from(ToolCall).where(ToolCall.run_id == run_id)
            )
        ).scalar_one()
    assert run is not None and run.tool_logs_cleared_at is not None
    assert run.tool_logs_cleared_count == 1 and run.tool_logs_retained_count == 1
    assert remaining == 1
    code, payload = await run_command(args, settings)
    assert code == EXIT_OK and payload["stats"]["deleted"] == 0


@pytest.mark.asyncio
async def test_cli_retention_checkpoints_dry_run_is_bounded(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await _seed_run(session_factory, age_days=31)
    args = _validated_args(["retention", "checkpoints", "--batch-size", "2"])
    code, payload = await run_command(args, settings)
    assert code == EXIT_OK
    assert payload["mode"] == "dry_run"
    assert payload["stats"]["deleted"] == 0
    assert payload["stats"]["eligible"] >= 1
    async with session_factory() as session:
        unmarked = (
            await session.execute(
                select(func.count())
                .select_from(ExecutionRun)
                .where(ExecutionRun.checkpoint_deleted_at.is_(None))
            )
        ).scalar_one()
    assert unmarked >= 1


@pytest.mark.asyncio
async def test_cli_retention_failure_returns_partial_safe_details_and_retries(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    _, _, run_id, _ = await _seed_run(session_factory, age_days=91, events=2)
    async with session_factory() as session:
        await session.execute(
            text(
                "CREATE OR REPLACE FUNCTION tf_block_cli_event_delete() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'blocked'; END; $$"
            )
        )
        await session.execute(
            text(
                "CREATE TRIGGER tf_block_cli_event_delete BEFORE DELETE ON task_events "
                "FOR EACH ROW EXECUTE FUNCTION tf_block_cli_event_delete()"
            )
        )
        await session.commit()
    args = _validated_args(
        ["retention", "events", "--apply", "--batch-size", "5", "--max-batches", "1"]
    )
    try:
        code, payload = await run_command(args, settings)
        assert code == EXIT_PARTIAL
        assert payload["ok"] is False
        assert payload["stats"]["failed"] == 1
        failure = payload["stats"]["failures"][0]
        assert failure["resource_id"] == str(run_id)
        assert failure["category"] == "unexpected_error"
        assert failure["retryable"] is True
        assert payload["duration_ms"] >= 0
        serialized = json.dumps(payload)
        assert "blocked" not in serialized
        assert "password" not in serialized.lower()
    finally:
        async with session_factory() as session:
            await session.execute(
                text("DROP TRIGGER IF EXISTS tf_block_cli_event_delete ON task_events")
            )
            await session.execute(text("DROP FUNCTION IF EXISTS tf_block_cli_event_delete()"))
            await session.commit()

    # The same bounded command succeeds after the transient block is gone.
    code, payload = await run_command(args, settings)
    assert code == EXIT_OK and payload["stats"]["deleted"] == 1
