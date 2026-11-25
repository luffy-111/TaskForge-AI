"""Canonical request fingerprints used by idempotency and tool audit.

The hash inputs are deliberately stable and explicit. Changing the canonical
form is a protocol change: historical idempotency fingerprints are persisted in
PostgreSQL and must remain replayable.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from typing import Any


def canonical_json(value: object) -> str:
    """Return a deterministic JSON representation (sorted keys, tight separators)."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )


def sha256_canonical(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def build_request_fingerprint(
    *,
    objective: str,
    conversation_id: uuid.UUID | str | None,
    config: Mapping[str, Any] | None,
) -> str:
    """Fingerprint a task-create request.

    `config` must already contain the effective config, including attachment
    references merged by TaskService. An omitted config and `{}` are equal.
    """
    payload = {
        "objective": objective.strip(),
        "conversation_id": str(conversation_id) if conversation_id is not None else None,
        "config": dict(config) if config else {},
    }
    return sha256_canonical(payload)


def build_tool_request_hash(
    *,
    tool_name: str,
    tool_version: str | None,
    params: Mapping[str, Any],
) -> str:
    """Bind an approval to the exact tool, version and canonical parameters."""
    return sha256_canonical(
        {
            "tool_name": tool_name,
            "tool_version": tool_version,
            "params": dict(params),
        }
    )


def build_tool_idempotency_key(
    *,
    run_id: uuid.UUID | str,
    step_logical_id: str,
    tool_name: str,
    params: Mapping[str, Any],
) -> str:
    """Run-scoped idempotency key for one logical tool call.

    Parameters are part of the hash, so changing any parameter produces a new
    key and cannot reuse the previous attempt's idempotency result.
    """
    return sha256_canonical(
        {
            "scope": "run",
            "run_id": str(run_id),
            "step_logical_id": step_logical_id,
            "tool_name": tool_name,
            "params": dict(params),
        }
    )


def build_cross_run_tool_idempotency_key(
    *,
    task_id: uuid.UUID | str,
    step_logical_id: str,
    tool_name: str,
    params: Mapping[str, Any],
) -> str:
    """Task-scoped key for an idempotent tool across Run retries."""
    return sha256_canonical(
        {
            "scope": "task",
            "task_id": str(task_id),
            "step_logical_id": step_logical_id,
            "tool_name": tool_name,
            "params": dict(params),
        }
    )
