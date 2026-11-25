"""Health check endpoints: liveness vs readiness."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.responses import failure, success

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def liveness() -> dict[str, object]:
    return success({"status": "alive"})


@router.get("/ready")
async def readiness(request: Request) -> JSONResponse:
    checks: dict[str, str] = {}
    healthy = True

    try:
        await request.app.state.db.check()
        checks["postgres"] = "ok"
    except Exception:  # noqa: BLE001 - report degraded, do not leak details
        logger.exception("PostgreSQL readiness check failed")
        checks["postgres"] = "unavailable"
        healthy = False

    try:
        await request.app.state.redis.check()
        checks["redis"] = "ok"
    except Exception:  # noqa: BLE001
        logger.exception("Redis readiness check failed")
        checks["redis"] = "unavailable"
        healthy = False

    checkpoints = request.app.state.checkpoints
    if checkpoints.enabled:
        try:
            await checkpoints.check()
            checks["checkpoint"] = "ok"
        except Exception:  # noqa: BLE001
            logger.exception("Checkpoint readiness check failed")
            checks["checkpoint"] = "unavailable"
            healthy = False
    else:
        checks["checkpoint"] = "disabled"

    if healthy:
        return JSONResponse(status_code=200, content=success({"status": "ready", "checks": checks}))
    return JSONResponse(
        status_code=503,
        content=failure(50301, "Service temporarily unavailable", {"checks": checks}),
    )
