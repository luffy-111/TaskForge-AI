"""任务的请求/响应模型（API.md 第四章）。"""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TaskStatus = Literal["pending", "running", "waiting_approval", "completed", "failed", "cancelled"]
CostStatus = Literal["unknown", "unpriced", "estimated", "actual"]

# Frozen Batch 03-B-A1 TaskCreate.config limits. These are intentionally
# independent of the HTTP body limit: a body below 1 MiB can still contain an
# oversized or excessively nested config object.
MAX_CONFIG_BYTES = 64 * 1024
MAX_CONFIG_DEPTH = 8
MAX_CONFIG_NODES = 1000
MAX_CONFIG_OBJECT_KEYS = 200
MAX_CONFIG_ARRAY_LENGTH = 100
MAX_CONFIG_STRING_LENGTH = 16384


def _validate_config_structure(config: dict[str, object]) -> None:
    """Validate depth, node count and scalar sizes without recursion."""
    stack: list[tuple[object, int]] = [(config, 1)]
    nodes = 0
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if nodes > MAX_CONFIG_NODES:
            raise ValueError(f"config exceeds {MAX_CONFIG_NODES} nodes")
        if depth > MAX_CONFIG_DEPTH:
            raise ValueError(f"config exceeds maximum depth {MAX_CONFIG_DEPTH}")

        if isinstance(value, dict):
            if len(value) > MAX_CONFIG_OBJECT_KEYS:
                raise ValueError(f"config object exceeds {MAX_CONFIG_OBJECT_KEYS} keys")
            for key, child in value.items():
                if len(key) > MAX_CONFIG_STRING_LENGTH:
                    raise ValueError("config key is too long")
                stack.append((child, depth + 1))
        elif isinstance(value, list):
            if len(value) > MAX_CONFIG_ARRAY_LENGTH:
                raise ValueError(f"config array exceeds {MAX_CONFIG_ARRAY_LENGTH} items")
            for child in value:
                stack.append((child, depth + 1))
        elif isinstance(value, str):
            if len(value) > MAX_CONFIG_STRING_LENGTH:
                raise ValueError(f"config string exceeds {MAX_CONFIG_STRING_LENGTH} characters")
        elif isinstance(value, bool) or value is None:
            continue
        elif isinstance(value, int):
            continue
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("config numbers must be finite")
        else:
            raise ValueError("config contains an unsupported value type")


def _validate_config_size(config: dict[str, object]) -> None:
    try:
        serialized = json.dumps(
            config,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("config must be JSON-serializable with finite numbers") from exc
    if len(serialized.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise ValueError(f"config exceeds {MAX_CONFIG_BYTES} bytes when serialized")


class TaskCreate(BaseModel):
    objective: str = Field(min_length=1, max_length=16000)
    conversation_id: uuid.UUID | None = None
    attachment_ids: list[uuid.UUID] = Field(default_factory=list)
    config: dict[str, object] | None = None

    @field_validator("objective")
    @classmethod
    def _objective_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("objective must not be blank")
        return value

    @field_validator("config")
    @classmethod
    def _config_within_limits(cls, value: dict[str, object] | None) -> dict[str, object] | None:
        if value is None:
            return None
        _validate_config_structure(value)
        _validate_config_size(value)
        return value


class TaskCreated(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    objective: str
    status: TaskStatus
    created_at: datetime


class TaskListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    objective: str
    status: TaskStatus
    total_tokens: int
    created_at: datetime
    completed_at: datetime | None


class TaskDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    objective: str
    status: TaskStatus
    final_answer: str | None
    total_tokens: int
    total_cost: Decimal | None
    cost_status: CostStatus
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class TaskCancelled(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: TaskStatus
