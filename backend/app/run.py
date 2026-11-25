"""Local development entrypoint that selects a psycopg-compatible event loop.

On Windows, uvicorn's default ProactorEventLoop cannot run psycopg async
connections. This entrypoint sets the selector policy before uvicorn creates
the loop. Production (Linux) can keep using the standard ``uvicorn`` command.
"""

from __future__ import annotations

import asyncio
import sys

import uvicorn

from app.core.config import get_settings


def main() -> None:
    if sys.platform == "win32":
        policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
        if policy is not None:
            asyncio.set_event_loop_policy(policy())
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
