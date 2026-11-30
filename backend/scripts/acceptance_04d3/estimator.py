"""Deterministic, explicitly-approximate Token estimates for 04-D-3-P.

This is NOT a proven Token upper bound. It serializes the complete Provider
request (including tools and JSON Schema) and applies a documented byte-based
heuristic with a safety factor. The real acceptance run must not proceed unless
the user has explicitly accepted this policy or a proven bound is supplied.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

from app.providers.schemas import LLMRequest

ALGORITHM = "utf8_bytes_div_3_safety_factor_v1"
LIMITATIONS = (
    "字节数启发式，不是 Tokenizer 计数；不覆盖平台模板、特殊 Token、隐藏推理 Token "
    "或供应商额外注入，不得作为严格 Token 上界。"
)


@dataclass(frozen=True)
class TokenEstimate:
    input_tokens: int
    output_reserve: int
    safety_factor: float
    algorithm: str = ALGORITHM
    limitations: str = LIMITATIONS

    @property
    def total_reserve(self) -> int:
        return self.input_tokens + self.output_reserve


def estimate_request(
    request: LLMRequest,
    *,
    max_output_tokens: int,
    safety_factor: float = 1.25,
) -> TokenEstimate:
    """Estimate input tokens from the complete serialized request.

    The entire request (messages, tools, schemas and all other fields) is
    serialized; no field is ignored. The estimate is deliberately labelled as
    an estimate, never as a mathematically proven upper bound.
    """
    if max_output_tokens <= 0:
        raise ValueError("max_output_tokens must be > 0")
    if safety_factor < 1.0:
        raise ValueError("safety_factor must be >= 1.0")

    payload = request.model_dump(mode="json")
    encoded = json.dumps(
        payload,
        ensure_ascii=True,  # larger than UTF-8 for non-ASCII; conservative for sizing
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    # Heuristic only: assume at most one token per three UTF-8 bytes, then add
    # headroom. This can under-estimate; it is not a proven upper bound.
    estimated = max(1, math.ceil(len(encoded) / 3 * safety_factor))
    return TokenEstimate(
        input_tokens=estimated,
        output_reserve=max_output_tokens,
        safety_factor=safety_factor,
    )


__all__ = [
    "ALGORITHM",
    "LIMITATIONS",
    "TokenEstimate",
    "estimate_request",
]
