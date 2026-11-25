"""Unified API response envelope per API.md."""

from __future__ import annotations

from typing import Any


def success(data: Any = None) -> dict[str, Any]:
    return {"code": 0, "message": "success", "data": data}


def failure(code: int, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return body
