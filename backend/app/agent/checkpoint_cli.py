"""Independent checkpoint schema setup / verification CLI.

Usage:
    uv run python -m app.agent.checkpoint_cli setup
    uv run python -m app.agent.checkpoint_cli check

The application startup path only verifies that the four catalog tables exist.
DDL is never run at import time and is not part of every startup.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence

from app.agent.checkpoint import CheckpointManager
from app.core.config import get_settings
from app.core.logging import configure_logging


def _configure_windows_event_loop() -> None:
    """psycopg async connections do not support Windows' ProactorEventLoop."""
    if sys.platform == "win32":
        policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
        if policy is not None:
            asyncio.set_event_loop_policy(policy())


async def _run(command: str) -> None:
    settings = get_settings()
    manager = CheckpointManager(settings)
    # setup() must be able to run before the schema check would pass.
    await manager.start(verify=command == "check")
    try:
        if command == "setup":
            await manager.setup()
            await manager.check()
        else:
            await manager.check()
    finally:
        await manager.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TaskForge checkpoint schema commands")
    parser.add_argument("command", choices=("setup", "check"))
    args = parser.parse_args(argv)

    _configure_windows_event_loop()
    configure_logging("INFO")
    try:
        asyncio.run(_run(args.command))
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        logging.getLogger(__name__).error("checkpoint_command_failed: %s", exc)
        return 1
    print(f"checkpoint {args.command}: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
