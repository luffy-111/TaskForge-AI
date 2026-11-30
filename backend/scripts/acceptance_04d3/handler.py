"""Acceptance execution handler wrapper: bind Task/Run identity for the ledger."""

from __future__ import annotations

from scripts.acceptance_04d3.context import ExecutionIdentity, current_identity

from app.agent.manager import ExecutionContext, ExecutionHandler, ExecutionOutcome


class AcceptanceExecutionHandler:
    def __init__(self, inner: ExecutionHandler, *, batch_id: str) -> None:
        self._inner = inner
        self._batch_id = batch_id

    async def run(self, context: ExecutionContext) -> ExecutionOutcome:
        token = current_identity.set(
            ExecutionIdentity(
                batch_id=self._batch_id,
                task_id=str(context.task_id),
                run_id=str(context.run_id),
            )
        )
        try:
            return await self._inner.run(context)
        finally:
            current_identity.reset(token)


__all__ = ["AcceptanceExecutionHandler"]
