"""Runtime assembly must fail closed before claiming any work."""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.checkpoint import CheckpointManager
from app.agent.errors import RuntimeNotConfiguredError
from app.agent.runtime_factory import build_runtime_components
from tests.conftest import make_settings


def _unused_session_factory() -> Any:
    """Gates fail before the session factory is ever touched."""
    return None


def test_runtime_factory_refuses_disabled_runtime() -> None:
    settings = make_settings(
        "postgresql+asyncpg://unused/unused",
        runtime_enabled=False,
        checkpoint_enabled=True,
    )
    with pytest.raises(RuntimeNotConfiguredError, match="disabled"):
        build_runtime_components(
            settings=settings,
            session_factory=_unused_session_factory(),
            checkpoints=CheckpointManager(settings),
        )


def test_runtime_factory_requires_checkpoint_store() -> None:
    settings = make_settings(
        "postgresql+asyncpg://unused/unused",
        runtime_enabled=True,
        checkpoint_enabled=False,
    )
    with pytest.raises(RuntimeNotConfiguredError, match="checkpoint"):
        build_runtime_components(
            settings=settings,
            session_factory=_unused_session_factory(),
            checkpoints=CheckpointManager(settings),
        )


def test_runtime_factory_requires_ready_provider() -> None:
    settings = make_settings(
        "postgresql+asyncpg://unused/unused",
        runtime_enabled=True,
        checkpoint_enabled=True,
        qwen_enabled=False,
    )
    with pytest.raises(RuntimeNotConfiguredError, match="Provider"):
        build_runtime_components(
            settings=settings,
            session_factory=_unused_session_factory(),
            checkpoints=CheckpointManager(settings),
        )
