"""Full, redacted evidence export for 04-D-3 browser acceptance.

The public REST API intentionally exposes a bounded view. This module reads the
acceptance Run directly from its isolated PostgreSQL database and serializes
only the business entities needed for human review. It never reads provider
credentials, request headers, raw model responses or checkpoint blobs.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.execution_run import ExecutionRun
from app.models.execution_step import ExecutionStep
from app.models.message import Message
from app.models.task import Task
from app.models.tool_call import ToolCall
from app.models.tool_result import ToolResult


def _jsonify(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonify(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonify(item) for item in value]
    return value


def _task(task: Task) -> dict[str, Any]:
    return _jsonify(
        {
            "id": task.id,
            "conversation_id": task.conversation_id,
            "objective": task.objective,
            "status": task.status,
            "final_answer": task.final_answer,
            "failure_reason": task.failure_reason,
            "total_tokens": task.total_tokens,
            "cost_status": task.cost_status,
            "started_at": task.started_at,
            "completed_at": task.completed_at,
            "created_at": task.created_at,
            "updated_at": task.updated_at,
        }
    )


def _run(run: ExecutionRun) -> dict[str, Any]:
    return _jsonify(
        {
            "id": run.id,
            "task_id": run.task_id,
            "run_number": run.run_number,
            "status": run.status,
            "retry_count": run.retry_count,
            "replan_count": run.replan_count,
            "token_usage": run.token_usage,
            "error_message": run.error_message,
            "started_at": run.started_at,
            "completed_at": run.completed_at,
            "created_at": run.created_at,
        }
    )


def _step(step: ExecutionStep) -> dict[str, Any]:
    input_data = step.input_data if isinstance(step.input_data, dict) else {}
    return _jsonify(
        {
            "id": step.id,
            "logical_id": step.logical_id,
            "plan_version": step.plan_version,
            "step_index": step.step_index,
            "step_type": step.step_type,
            "name": step.name,
            "description": step.description,
            "status": step.status,
            "tool_name": input_data.get("tool_name"),
            "tool_args": input_data.get("tool_args"),
            "depends_on_logical": input_data.get("depends_on_logical"),
            "completion_criteria": input_data.get("completion_criteria"),
            "acceptance_criteria": input_data.get("acceptance_criteria"),
            "attempt_count": step.attempt_count,
            "error_message": step.error_message,
            "started_at": step.started_at,
            "completed_at": step.completed_at,
        }
    )


def _tool_call(call: ToolCall) -> dict[str, Any]:
    return _jsonify(
        {
            "id": call.id,
            "step_id": call.step_id,
            "logical_call_id": call.logical_call_id,
            "tool_name": call.tool_name,
            "tool_version": call.tool_version,
            "status": call.status,
            "risk_level": call.risk_level,
            "requires_approval": call.requires_approval,
            "retry_count": call.retry_count,
            "input_params": call.input_params,
            "started_at": call.started_at,
            "completed_at": call.completed_at,
        }
    )


def _tool_result(result: ToolResult) -> dict[str, Any]:
    return _jsonify(
        {
            "id": result.id,
            "tool_call_id": result.tool_call_id,
            "attempt_number": result.attempt_number,
            "outcome": result.outcome,
            "output_data": result.output_data,
            "error_type": result.error_type,
            "error_message": result.error_message,
            "execution_time_ms": result.execution_time_ms,
            "created_at": result.created_at,
        }
    )


def _message(message: Message) -> dict[str, Any]:
    return _jsonify(
        {
            "id": message.id,
            "conversation_id": message.conversation_id,
            "task_id": message.task_id,
            "role": message.role,
            "content": message.content,
            "content_type": message.content_type,
            "created_at": message.created_at,
        }
    )


def _plans(steps: list[ExecutionStep]) -> list[dict[str, Any]]:
    grouped: dict[int, dict[str, Any]] = {}
    for step in steps:
        version = int(step.plan_version)
        plan = grouped.setdefault(
            version,
            {"plan_version": version, "acceptance_criteria": [], "steps": []},
        )
        input_data = step.input_data if isinstance(step.input_data, dict) else {}
        criteria = input_data.get("acceptance_criteria")
        if isinstance(criteria, list) and criteria:
            plan["acceptance_criteria"] = _jsonify(criteria)
        plan["steps"].append(_step(step))
    return [grouped[version] for version in sorted(grouped)]


async def collect_run_evidence(
    database_url: str,
    *,
    task_id: str,
    run_id: str,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Read one acceptance Run and return redacted, JSON-ready evidence.

    A fresh NullPool engine is created in the caller's event loop. The isolated
    Runtime's engine is used by the Uvicorn loop, so reusing it here would bind
    connections to a second loop.
    """
    task_uuid = uuid.UUID(task_id)
    run_uuid = uuid.UUID(run_id)
    engine = create_async_engine(database_url, poolclass=NullPool)
    session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
        engine, expire_on_commit=False
    )
    try:
        return await _collect(session_factory, task_uuid, run_uuid, conversation_id)
    finally:
        await engine.dispose()


async def _collect(
    session_factory: async_sessionmaker[AsyncSession],
    task_uuid: uuid.UUID,
    run_uuid: uuid.UUID,
    conversation_id: str | None,
) -> dict[str, Any]:
    async with session_factory() as session:
        task = await session.get(Task, task_uuid)
        run = await session.get(ExecutionRun, run_uuid)
        if task is None or run is None:
            raise RuntimeError("acceptance task/run not found for evidence export")
        steps = list(
            (
                await session.execute(
                    select(ExecutionStep)
                    .where(ExecutionStep.run_id == run_uuid)
                    .order_by(ExecutionStep.plan_version, ExecutionStep.step_index)
                )
            ).scalars()
        )
        calls = list(
            (
                await session.execute(
                    select(ToolCall)
                    .where(ToolCall.run_id == run_uuid)
                    .order_by(ToolCall.started_at, ToolCall.id)
                )
            ).scalars()
        )
        results = list(
            (
                await session.execute(
                    select(ToolResult)
                    .join(ToolCall, ToolCall.id == ToolResult.tool_call_id)
                    .where(ToolCall.run_id == run_uuid)
                    .order_by(ToolResult.created_at, ToolResult.attempt_number)
                )
            ).scalars()
        )
        messages: list[Message] = []
        if conversation_id is not None:
            messages = list(
                (
                    await session.execute(
                        select(Message)
                        .where(Message.conversation_id == uuid.UUID(conversation_id))
                        .order_by(Message.created_at, Message.id)
                    )
                ).scalars()
            )
    return {
        "task": _task(task),
        "run": _run(run),
        "plans": _plans(steps),
        "steps": [_step(step) for step in steps],
        "tool_calls": [_tool_call(call) for call in calls],
        "tool_results": [_tool_result(result) for result in results],
        "messages": [_message(message) for message in messages],
        "source": "isolated_postgresql",
    }


def collect_ledger_attempts(
    ledger_path: Path,
    diagnostics: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Export only whitelisted per-attempt ledger facts for one acceptance Run.

    The ledger is opened read-only. Attempts are selected by the attempt IDs
    recorded by this process's diagnostics, because ``attempts.run_id`` stores
    the execution Run UUID rather than the acceptance ``--run-id`` label. Raw
    request/response bodies, headers, API keys and environment values are never
    stored in the ledger, and this function only selects the explicit fields
    below.
    """
    if not ledger_path.exists():
        return []
    by_attempt = {
        str(item.get("attempt_id")): item
        for item in (diagnostics or [])
        if isinstance(item, dict) and item.get("attempt_id")
    }
    attempt_ids = list(by_attempt)
    if not attempt_ids:
        return []
    try:
        connection = sqlite3.connect(
            f"file:{ledger_path.as_posix()}?mode=ro", uri=True, timeout=5.0
        )
    except sqlite3.Error:
        return []
    connection.row_factory = sqlite3.Row
    placeholders = ",".join("?" for _ in attempt_ids)
    try:
        rows = connection.execute(
            "SELECT attempt_id, status, error_class, uncertain_reason, "
            "input_reserve, output_reserve, total_reserve, created_at, updated_at "
            f"FROM attempts WHERE attempt_id IN ({placeholders}) "
            "ORDER BY created_at, attempt_id",
            attempt_ids,
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        connection.close()

    exported: list[dict[str, Any]] = []
    for row in rows:
        attempt_id = str(row["attempt_id"])
        record = by_attempt.get(attempt_id, {})
        exported.append(
            {
                "attempt_id": attempt_id,
                "status": row["status"],
                "error_class": row["error_class"],
                "uncertain_reason": row["uncertain_reason"],
                "input_reserve": int(row["input_reserve"]),
                "output_reserve": int(row["output_reserve"]),
                "total_reserve": int(row["total_reserve"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "elapsed_ms": record.get("elapsed_ms"),
                "transport_error_class": record.get("transport_error_class"),
                "provider_error_class": record.get("provider_error_class"),
                "timeout_phase": record.get("timeout_phase"),
            }
        )
    return exported


__all__ = ["collect_ledger_attempts", "collect_run_evidence"]
