"""FastAPI application factory and lifecycle management."""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.agent.checkpoint import CheckpointManager
from app.agent.coordinator import ExecutionCoordinator
from app.agent.manager import ExecutionHandler
from app.agent.recovery import RecoveryService
from app.agent.runtime_factory import RuntimeComponents, build_runtime_components
from app.api.health import router as health_router
from app.api.router import api_router
from app.core.body_limit import (
    BodyLimitExceeded,
    BodyLimitMiddleware,
    BodyLimitTimeout,
)
from app.core.config import Settings, get_settings
from app.core.database import Database
from app.core.db_errors import database_error_label, is_transient_database_error
from app.core.exceptions import AppError, RateLimitedError
from app.core.logging import configure_logging
from app.core.proxy_headers import TrustedProxyHeadersMiddleware, parse_trusted_proxy_networks
from app.core.redis import RedisClient
from app.core.responses import failure
from app.ratelimit.headers import rate_limit_headers
from app.ratelimit.middleware import IPRateLimitMiddleware
from app.ratelimit.service import build_rate_limit_service
from app.services.account_lifecycle_jobs import AccountLifecycleJobService
from app.services.approval import ApprovalService
from app.services.finalization import FinalizationService
from app.services.sse import SSEConnectionManager

logger = logging.getLogger(__name__)


def _install_sse_shutdown_signal_hook(
    manager: SSEConnectionManager,
) -> list[tuple[int, Any]]:
    """在 Uvicorn 的 SIGTERM/SIGINT 处理器前先唤醒 SSE 流。

    Uvicorn 0.32 的 graceful shutdown 先等待活动连接结束，之后才执行 lifespan
    shutdown；若只在 lifespan finally 通知 SSE，活动长连接会阻塞该等待。此处
    仅包装 Uvicorn 自身的 ``handle_exit``（非 main thread 或其他服务器的处理器
    不触碰），先设置 SSE 停机事件，再调用原处理器。
    """
    if threading.current_thread() is not threading.main_thread():
        return []
    installed: list[tuple[int, Any]] = []
    for signum in (signal.SIGTERM, signal.SIGINT):
        previous = signal.getsignal(signum)
        owner = getattr(previous, "__self__", None)
        if previous is None or owner is None:
            continue
        if getattr(previous, "__name__", "") != "handle_exit":
            continue
        if not type(owner).__module__.startswith("uvicorn"):
            continue

        def handler(
            received: int,
            frame: Any,
            _previous: Any = previous,
            _manager: SSEConnectionManager = manager,
        ) -> None:
            _manager.request_shutdown()
            _previous(received, frame)

        setattr(handler, "__sse_shutdown_hook__", True)  # noqa: B010
        signal.signal(signum, handler)
        installed.append((signum, previous))
    return installed


def _restore_signal_handlers(installed: list[tuple[int, Any]]) -> None:
    for signum, previous in installed:
        try:
            signal.signal(signum, previous)
        except (ValueError, OSError):
            pass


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
        # Fail closed before any resource is opened or any request can be served.
        app_settings.validate_security()
        if app_settings.environment != "production":
            # Development/test intentionally allow localhost, HTTP and isolated
            # default credentials; make that relaxation explicit in the logs.
            logger.warning(
                "non_production_security_profile",
                extra={
                    "extra_fields": {
                        "environment": app_settings.environment,
                        "relaxations": "localhost/http/database-defaults allowed",
                    }
                },
            )
        app.state.settings = app_settings
        app.state.rate_limit = None
        app.state.db = Database(app_settings)
        app.state.redis = RedisClient(app_settings)
        app.state.checkpoints = CheckpointManager(app_settings)
        app.state.sse = SSEConnectionManager(
            max_connections_per_user=app_settings.sse_max_connections_per_user,
            max_global_connections=app_settings.sse_max_global_connections,
        )
        sse_signal_restore = _install_sse_shutdown_signal_hook(app.state.sse)
        app.state.coordinator = None
        app.state.runtime_components = None
        try:
            app.state.rate_limit = build_rate_limit_service(app_settings)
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
                            account_jobs=AccountLifecycleJobService(
                                session_factory=app.state.db.session_factory,
                                settings=app_settings,
                                owner=f"{coordinator.instance_id}:account-jobs",
                                cancel_callback=coordinator.cancel_local,
                            ),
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
            # 先非阻塞地通知 SSE 流在下一轮询点结束，避免为 SSE 单独引入
            # 额外无限等待阶段；随后按既有顺序停止 Runtime 并关闭资源。
            sse_manager: SSEConnectionManager = app.state.sse
            sse_manager.request_shutdown()
            _restore_signal_handlers(sse_signal_restore)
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
            # SSE 只使用 DB；有界等待其退出后，才能安全 dispose Engine。
            await sse_manager.shutdown(timeout_seconds=app_settings.sse_shutdown_grace_seconds)
            components = app.state.runtime_components
            app.state.runtime_components = None
            if components is not None:
                await components.aclose()
            await app.state.checkpoints.close()
            try:
                if app.state.rate_limit is not None:
                    await app.state.rate_limit.close()
            finally:
                await app.state.redis.close()
                await app.state.db.dispose()
            logger.info("application_stopped")

    expose_api_docs = app_settings.environment != "production"
    app = FastAPI(
        title=app_settings.app_name,
        version="0.1.0",
        docs_url="/docs" if expose_api_docs else None,
        redoc_url="/redoc" if expose_api_docs else None,
        openapi_url="/openapi.json" if expose_api_docs else None,
        lifespan=lifespan,
    )

    # Starlette inserts each new middleware at position 0. Adding IP first,
    # then BodyLimit, then CORS yields:
    # ServerError -> CORS -> BodyLimit -> IPRateLimit -> Exception -> Router.
    # IP rejection therefore happens before FastAPI reads the request body.
    app.add_middleware(IPRateLimitMiddleware, settings=app_settings)
    app.add_middleware(BodyLimitMiddleware, settings=app_settings)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID"],
        expose_headers=[
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-RateLimit-Reset",
            "Retry-After",
        ],
        max_age=3600,
    )
    if app_settings.proxy_headers_enabled:
        trusted_networks = parse_trusted_proxy_networks(app_settings.forwarded_allow_ips)
        if trusted_networks:
            # Outermost middleware: resolves scope["client"]/scope["scheme"]
            # from trusted reverse-proxy peers BEFORE IPRateLimitMiddleware runs.
            app.add_middleware(
                TrustedProxyHeadersMiddleware,
                trusted_networks=trusted_networks,
            )

    # ---- exception handlers -------------------------------------------------
    @app.exception_handler(AppError)
    async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        headers: dict[str, str] = {}
        if isinstance(exc, RateLimitedError):
            decision = getattr(request.state, "rate_limit_decision", None)
            headers = (
                rate_limit_headers(decision, include_retry_after=True)
                if decision is not None
                else {"Retry-After": "60"}
            )
        return JSONResponse(
            status_code=exc.status_code,
            content=failure(exc.code, exc.message, exc.details),
            headers=headers,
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

    def _body_limit_response(
        request: Request, *, status_code: int, code: int, message: str
    ) -> JSONResponse:
        headers: dict[str, str] = {}
        if request.scope.get("http_version", "1.1") in {"1.0", "1.1"}:
            headers["Connection"] = "close"
        return JSONResponse(
            status_code=status_code,
            content=failure(code, message),
            headers=headers,
        )

    @app.exception_handler(BodyLimitExceeded)
    async def _body_limit_exceeded_handler(
        request: Request, exc: BodyLimitExceeded
    ) -> JSONResponse:
        return _body_limit_response(
            request,
            status_code=413,
            code=41301,
            message="Request body too large",
        )

    @app.exception_handler(BodyLimitTimeout)
    async def _body_limit_timeout_handler(request: Request, exc: BodyLimitTimeout) -> JSONResponse:
        return _body_limit_response(
            request,
            status_code=408,
            code=40001,
            message="Request body read timeout",
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        # FastAPI converts JSON decoder failures (including RecursionError from
        # deeply nested input and UnicodeDecodeError from invalid UTF-8) into a
        # generic HTTPException(400, "There was an error parsing the body").
        # Keep the public error envelope instead of leaking Starlette's shape.
        if exc.status_code == 400 and exc.detail == "There was an error parsing the body":
            return JSONResponse(
                status_code=400,
                content=failure(40001, "Malformed request body"),
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )

    @app.exception_handler(SQLAlchemyError)
    async def _database_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        # Pool checkout, lock/statement waits and connection loss are resource
        # failures, not business capacity rejections. Integrity/programming
        # errors keep the internal-error boundary and are never disguised as 503.
        if is_transient_database_error(exc):
            logger.warning(
                "database_temporarily_unavailable",
                extra={"extra_fields": {"category": database_error_label(exc)}},
            )
            return JSONResponse(
                status_code=503,
                content=failure(50301, "Service temporarily unavailable"),
            )
        logger.error(
            "database_error",
            extra={"extra_fields": {"category": database_error_label(exc)}},
        )
        return JSONResponse(status_code=500, content=failure(50001, "Internal server error"))

    @app.exception_handler(ConnectionError)
    async def _connection_error_handler(request: Request, exc: ConnectionError) -> JSONResponse:
        # asyncpg may raise socket-level ConnectionError directly before
        # SQLAlchemy can wrap it. A refused/reset database socket is a transient
        # infrastructure failure, not an application 500.
        logger.warning(
            "database_connection_unavailable",
            extra={"extra_fields": {"category": database_error_label(exc)}},
        )
        return JSONResponse(
            status_code=503,
            content=failure(50301, "Service temporarily unavailable"),
        )

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_exception")
        return JSONResponse(status_code=500, content=failure(50001, "Internal server error"))

    app.include_router(health_router)
    app.include_router(api_router, prefix="/api/v1")
    return app


app = create_app()
