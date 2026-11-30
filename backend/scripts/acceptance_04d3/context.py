"""Context variables that bind one acceptance attempt to Task/Run identity."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

from scripts.acceptance_04d3.ledger import AcceptanceLedger, Reservation


@dataclass(frozen=True)
class ExecutionIdentity:
    batch_id: str
    task_id: str
    run_id: str


@dataclass(frozen=True)
class AttemptContext:
    ledger: AcceptanceLedger
    reservation: Reservation
    allowed_model: str
    allowed_url: str
    allowed_path: str


current_identity: ContextVar[ExecutionIdentity | None] = ContextVar(
    "acceptance_identity", default=None
)
current_attempt: ContextVar[AttemptContext | None] = ContextVar("acceptance_attempt", default=None)


__all__ = ["AttemptContext", "ExecutionIdentity", "current_attempt", "current_identity"]
