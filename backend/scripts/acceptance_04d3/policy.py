"""04-D-3 acceptance-only budget policy and ledger primitives.

Nothing in this package is imported by the production application. The package
exists to prepare the real-Qwen acceptance batch without changing Runtime,
Provider, API, schema, migrations or dependencies.
"""

from __future__ import annotations

from app.core.execution_errors import BudgetExceededError

SCHEMA_VERSION = 1
STRICT_UNPROVEN = "STRICT_UNPROVEN"
ESTIMATED_AUTHORIZED = "ESTIMATED_AUTHORIZED"
TOKEN_POLICIES = (STRICT_UNPROVEN, ESTIMATED_AUTHORIZED)

BATCH_ATTEMPT_LIMIT = 30
TASK_ATTEMPT_LIMIT = 6
BATCH_TOKEN_LIMIT = 60_000
TASK_TOKEN_LIMIT = 20_000
REAL_QWEN_MAX_OUTPUT_TOKENS = 4096


class AcceptanceBudgetError(Exception):
    """Base class for acceptance-budget control failures."""


class AcceptanceBudgetRejected(BudgetExceededError):
    """A reservation was refused before any HTTP request was sent.

    Inherits the production control-plane exception so Agent nodes classify the
    refusal as ``budget_exhausted`` and never treat it as a retryable Provider
    error.
    """

    def __init__(self, message: str, *, scope: str = "llm") -> None:
        super().__init__(message, scope=scope)


class AcceptanceLedgerError(AcceptanceBudgetError):
    """The local acceptance ledger is missing, corrupt or incompatible."""


class AcceptanceLedgerConflict(AcceptanceLedgerError):
    """A different batch identity already owns this ledger."""


class AcceptanceUsageError(AcceptanceBudgetRejected):
    """Usage is invalid, inconsistent or exceeds its reservation."""

    def __init__(self, message: str) -> None:
        super().__init__(message, scope="tokens")


class AcceptanceTransportError(AcceptanceBudgetError):
    """The transport boundary rejected a request that was not registered."""
