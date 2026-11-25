"""FastAPI application factory and lifecycle management."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app.agent.checkpoint import CheckpointManager
from app.api.health import router as health_router
from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.core.database import Database
from app.core.exceptions import AppError
from app.core.logging import configure_logging
from app.core.ratelimit import limiter
from app.core.redis import RedisClient
from app.core.responses import failure

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    configure_logging(app_settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app_settings.validate_for_production()
        app.state.settings = app_settings
        app.state.db = Database(app_settings)
        app.state.redis = RedisClient(app_settings)
        app.state.checkpoints = CheckpointManager(app_settings)
        try:
            await app.state.checkpoints.start()
            logger.info(
                "application_started",
                extra={
                    "extra_fields": {
                        "environment": app_settings.environment,
                        "execution_mode": "single-instance/single-worker",
                    }
                },
            )
            yield
        finally:
            await app.state.checkpoints.close()
            await app.state.redis.close()
            await app.state.db.dispose()
            logger.info("application_stopped")

    app = FastAPI(
        title=app_settings.app_name,
        version="0.1.0",
        docs_url="/docs"
        if app_settings.debug or app_settings.environment != "production"
        else None,
        lifespan=lifespan,
    )

    limiter.enabled = app_settings.rate_limit_enabled
    app.state.limiter = limiter

    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        max_age=3600,
    )

    # ---- exception handlers -------------------------------------------------
    @app.exception_handler(AppError)
    async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=failure(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(RateLimitExceeded)
    async def _rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
        return JSONResponse(
            status_code=429,
            content=failure(42901, "Too many requests"),
            headers={"Retry-After": "60"},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {
                "loc": list(err.get("loc", [])),
                "msg": err.get("msg", ""),
                "type": err.get("type", ""),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=failure(42201, "Validation failed", {"errors": details}),
        )

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_exception")
        return JSONResponse(status_code=500, content=failure(50001, "Internal server error"))

    app.include_router(health_router)
    app.include_router(api_router, prefix="/api/v1")
    return app


app = create_app()
