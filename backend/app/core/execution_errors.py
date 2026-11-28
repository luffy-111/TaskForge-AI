"""Execution control-plane errors shared by Agent, Provider guards and Tool services.

These errors are deterministic terminations, not provider failures: the Provider
must never convert them into retryable errors, and the Graph must not describe
them as successful execution.
"""

from __future__ import annotations


class ExecutionControlError(RuntimeError):
    """Base class for deterministic execution-control terminations."""


class BudgetExceededError(ExecutionControlError):
    """The persistent execution budget has no remaining capacity."""

    def __init__(self, message: str, *, scope: str = "llm") -> None:
        self.scope = scope
        super().__init__(message)


class DeadlineExceededError(ExecutionControlError):
    """The persisted global execution deadline has passed."""


class BudgetPersistenceError(ExecutionControlError):
    """A budget reservation/confirmation could not be persisted safely."""


class ReplanExhaustedError(ExecutionControlError):
    """No replanning attempts remain for this Run."""
