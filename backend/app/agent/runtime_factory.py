"""Formal 03-D runtime assembly and startup gates.

Runtime stays default-off. When ``runtime_enabled=true``, startup fails closed
unless the checkpoint schema is enabled and the configured Provider is ready.
No network request is made during assembly; the first real model call only
happens for a claimed Run and is still bounded by the persistent budget guard.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import CheckpointManager
from app.agent.errors import RuntimeNotConfiguredError
from app.agent.manager import ExecutionHandler
from app.agent.runtime import GraphExecutionHandler
from app.core.config import Settings
from app.providers.factory import build_provider, provider_configuration_status
from app.services.approval import ApprovalService
from app.services.finalization import FinalizationService
from app.tools.registry import build_default_registry


@dataclass(frozen=True)
class RuntimeComponents:
    handler: ExecutionHandler
    finalization: FinalizationService
    approvals: ApprovalService
    owns_provider: bool = True

    async def aclose(self) -> None:
        if self.owns_provider and isinstance(self.handler, GraphExecutionHandler):
            await self.handler.aclose()


def build_runtime_components(
    *,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    checkpoints: CheckpointManager,
) -> RuntimeComponents:
    if not settings.runtime_enabled:
        raise RuntimeNotConfiguredError("runtime is disabled")
    if not checkpoints.enabled:
        raise RuntimeNotConfiguredError("runtime requires the checkpoint store")
    status = provider_configuration_status(settings)
    if not status.ready:
        reason = status.reason or ("missing: " + ", ".join(status.missing))
        raise RuntimeNotConfiguredError("runtime requires a ready Provider; " + reason)
    provider = build_provider(settings)
    registry = build_default_registry()
    handler = GraphExecutionHandler(
        settings=settings,
        session_factory=session_factory,
        checkpoints=checkpoints,
        provider=provider,
        registry=registry,
    )
    return RuntimeComponents(
        handler=handler,
        finalization=FinalizationService(session_factory),
        approvals=ApprovalService(
            session_factory=session_factory,
            approval_ttl_seconds=settings.approval_ttl_seconds,
        ),
    )


__all__ = ["RuntimeComponents", "build_runtime_components"]
