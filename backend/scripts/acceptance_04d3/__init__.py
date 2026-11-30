"""04-D-3 acceptance-only budget tooling (no production imports)."""

from __future__ import annotations

from scripts.acceptance_04d3.guard import AcceptanceAttemptGuard
from scripts.acceptance_04d3.ledger import AcceptanceLedger, AcceptancePolicy
from scripts.acceptance_04d3.policy import (
    BATCH_ATTEMPT_LIMIT,
    BATCH_TOKEN_LIMIT,
    ESTIMATED_AUTHORIZED,
    STRICT_UNPROVEN,
    TASK_ATTEMPT_LIMIT,
    TASK_TOKEN_LIMIT,
)


def make_policy(
    batch_id: str = "batch-test-01",
    *,
    token_policy: str = STRICT_UNPROVEN,
    authorized: bool = False,
    **overrides: int,
) -> AcceptancePolicy:
    values: dict[str, object] = {
        "batch_id": batch_id,
        "batch_attempt_limit": overrides.get("batch_attempt_limit", BATCH_ATTEMPT_LIMIT),
        "task_attempt_limit": overrides.get("task_attempt_limit", TASK_ATTEMPT_LIMIT),
        "batch_token_limit": overrides.get("batch_token_limit", BATCH_TOKEN_LIMIT),
        "task_token_limit": overrides.get("task_token_limit", TASK_TOKEN_LIMIT),
        "token_policy": token_policy,
        "token_policy_authorized": authorized,
    }
    return AcceptancePolicy(**values)  # type: ignore[arg-type]


__all__ = [
    "AcceptanceAttemptGuard",
    "AcceptanceLedger",
    "AcceptancePolicy",
    "ESTIMATED_AUTHORIZED",
    "STRICT_UNPROVEN",
    "make_policy",
]
