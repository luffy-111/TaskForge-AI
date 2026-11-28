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
from app.agent.coordinator import ExecutionCoordinator
from app.agent.manager import ExecutionHandler
from app.agent.recovery import RecoveryService
from app.agent.runtime_factory import RuntimeComponents, build_runtime_components
from app.api.health import router as health_router
from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.core.database import Database
from app.core.exceptions import AppError
from app.core.logging import configure_logging
from app.core.ratelimit import limiter
from app.core.redis import RedisClient
from app.core.responses import failure
from app.services.approval import ApprovalService
from app.services.finalization import FinalizationService

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    execution_handler: ExecutionHandler | None = None,
    runtime_components: RuntimeComponents | None = None,
) -> FastAPI:
    app_settings = settings or get_settings()
    configure_logging(app_settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app_settings.validate_for_production()
        app.state.settings = app_settings
        app.state.db = Database(app_settings)
        app.state.redis = RedisClient(app_settings)
        app.state.checkpoints = CheckpointManager(app_settings)
        app.state.coordinator = None
        app.state.runtime_components = None
        try:
            await app.state.checkpoints.start()
            if app_settings.runtime_enabled:
                components = runtime_components
                formal_runtime = False
                if components is None:
                    if execution_handler is None:
                        components = build_runtime_components(
                            settings=app_settings,
                            session_factory=app.state.db.session_factory,
                            checkpoints=app.state.checkpoints,
                        )
                        formal_runtime = True
                    else:
                        components = RuntimeComponents(
                            handler=execution_handler,
                            finalization=FinalizationService(app.state.db.session_factory),
                            approvals=ApprovalService(
                                session_factory=app.state.db.session_factory,
                                approval_ttl_seconds=app_settings.approval_ttl_seconds,
                            ),
                            owns_provider=False,
                        )
                app.state.runtime_components = components
                coordinator = ExecutionCoordinator(
                    settings=app_settings,
                    session_factory=app.state.db.session_factory,
                    handler=components.handler,
                    finalization=components.finalization,
                )
                if app_settings.recovery_enabled or formal_runtime:
                    coordinator.attach_recovery(
                        RecoveryService(
                            settings=app_settings,
                            session_factory=app.state.db.session_factory,
                            instance_id=coordinator.instance_id,
                            approvals=components.approvals,
                            admission=coordinator,
                        )
                    )
                # Install the coordinator before starting it so a partial startup
                # failure still stops the dispatcher/recovery through the finally
                # block below.
                app.state.coordinator = coordinator
                await coordinator.start()
            logger.info(
                "application_started",
                extra={
                    "extra_fields": {
                        "environment": app_settings.environment,
                        "execution_mode": "single-instance/single-worker",
                        "runtime_enabled": app_settings.runtime_enabled,
                    }
                },
            )
            yield
        finally:
            if app.state.coordinator is not None:
                coordinator = app.state.coordinator
                app.state.coordinator = None
                report = await coordinator.stop()
                if not report.clean:
                    # 仍有 Handler 未确认退出或 Dispatcher 未停止时，不得关闭
                    # 它可能仍在使用的 DB/Checkpointer 资源，也不得报告干净退出。
                    logger.critical(
                        "application_shutdown_incomplete",
                        extra={
                            "extra_fields": {
                                "dispatcher_stopped": report.dispatcher_stopped,
                                "recovery_stopped": report.recovery_stopped,
                                "unconfirmed_run_ids": sorted(
                                    str(run_id) for run_id in report.unconfirmed_run_ids
                                ),
                            }
                        },
                    )
                    raise RuntimeError(
                        "Execution shutdown incomplete; refusing to close runtime resources"
                    )
            components = app.state.runtime_components
            app.state.runtime_components = None
            if components is not None:
                await components.aclose()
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
