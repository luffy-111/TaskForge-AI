"""Canonical fingerprints for task creation and tool idempotency."""

from __future__ import annotations

import uuid

from app.core.idempotency import (
    build_cross_run_tool_idempotency_key,
    build_request_fingerprint,
    build_tool_idempotency_key,
    build_tool_request_hash,
)


def test_task_fingerprint_normalises_config_order_and_blank_objective() -> None:
    conversation_id = uuid.uuid4()
    first = build_request_fingerprint(
        objective="  task  ", conversation_id=conversation_id, config={"a": 1, "b": 2}
    )
    second = build_request_fingerprint(
        objective="task", conversation_id=conversation_id, config={"b": 2, "a": 1}
    )
    assert first == second
    assert len(first) == 64


def test_task_fingerprint_changes_with_semantics() -> None:
    base = build_request_fingerprint(objective="task", conversation_id=None, config={})
    assert base != build_request_fingerprint(
        objective="task", conversation_id=None, config={"temperature": 0.1}
    )
    assert base != build_request_fingerprint(
        objective="task", conversation_id=uuid.uuid4(), config={}
    )


def test_tool_request_hash_binds_name_version_and_params() -> None:
    base = build_tool_request_hash(tool_name="search", tool_version="1", params={"q": "x"})
    assert base == build_tool_request_hash(tool_name="search", tool_version="1", params={"q": "x"})
    assert base != build_tool_request_hash(tool_name="search", tool_version="2", params={"q": "x"})
    assert base != build_tool_request_hash(tool_name="search", tool_version="1", params={"q": "y"})
    assert len(base) == 64


def test_tool_idempotency_keys_are_stable_and_parameter_sensitive() -> None:
    run_id = uuid.uuid4()
    base = build_tool_idempotency_key(
        run_id=run_id, step_logical_id="step-1", tool_name="write", params={"path": "a"}
    )
    assert base == build_tool_idempotency_key(
        run_id=run_id, step_logical_id="step-1", tool_name="write", params={"path": "a"}
    )
    assert base != build_tool_idempotency_key(
        run_id=run_id, step_logical_id="step-1", tool_name="write", params={"path": "b"}
    )
    assert base != build_tool_idempotency_key(
        run_id=uuid.uuid4(), step_logical_id="step-1", tool_name="write", params={"path": "a"}
    )


def test_cross_run_tool_idempotency_scopes_to_task() -> None:
    task_id = uuid.uuid4()
    first = build_cross_run_tool_idempotency_key(
        task_id=task_id, step_logical_id="step-1", tool_name="write", params={"path": "a"}
    )
    second = build_cross_run_tool_idempotency_key(
        task_id=task_id, step_logical_id="step-1", tool_name="write", params={"path": "a"}
    )
    assert first == second
    assert first != build_cross_run_tool_idempotency_key(
        task_id=uuid.uuid4(), step_logical_id="step-1", tool_name="write", params={"path": "a"}
    )
