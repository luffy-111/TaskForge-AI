"""Runtime-enabled isolated backend for the 04-C-2 real execution acceptance.

This starts the real FastAPI app, real PostgreSQL (pgserver), real Alembic
schema, real checkpoints, real coordinator and real Agent graph. Only the
external LLM transport is replaced by a deterministic in-process provider;
Qwen is never called. Runtime stays isolated on port 8001 and a temporary
database under the same ``tf_e2e_pg_`` cleanup prefix as the main E2E backend.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

import pgserver
import uvicorn

BACKEND_DIR = Path(__file__).resolve().parents[3] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agent.checkpoint import CheckpointManager  # noqa: E402
from app.agent.runtime import GraphExecutionHandler  # noqa: E402
from app.agent.runtime_factory import RuntimeComponents  # noqa: E402
from app.agent.semantic_verifier import SEMANTIC_VERIFIER_MARKER  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.database import Database  # noqa: E402
from app.main import create_app  # noqa: E402
from app.providers.base import AttemptGuard, BaseProvider  # noqa: E402
from app.providers.schemas import LLMRequest, LLMResponse, ModelCapabilities  # noqa: E402
from app.providers.schemas import TokenUsage as ProviderTokenUsage  # noqa: E402
from app.services.approval import ApprovalService  # noqa: E402
from app.services.finalization import FinalizationService  # noqa: E402
from app.tools.registry import build_default_registry  # noqa: E402
from run_backend import FakeRedisServer, _run_alembic  # noqa: E402

# psycopg 的异步连接池不支持 Windows 默认的 ProactorEventLoop；
# 真实 Checkpoint 必须在 Selector 事件循环上运行。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

HOST = "127.0.0.1"
PORT = 8001
JWT_SECRET = "e2e-runtime-secret-0123456789abcdef0123456789abcdef"

PLAN_PAYLOAD: dict[str, object] = {
    "steps": [
        {
            "id": "calc",
            "name": "计算表达式",
            "description": "使用 calculator 工具计算 (128 * 36) + 579",
            "tool_name": "calculator",
            "tool_args": {"expression": "(128 * 36) + 579"},
            "depends_on": [],
            "completion_criteria": ["calculator 返回 5187"],
        }
    ],
    "acceptance_criteria": ["最终结果为 5187"],
}


class RuntimeFakeProvider(BaseProvider):
    """Deterministic Provider double for the real runtime acceptance path.

    Planning and replanning return a real calculator plan; semantic verification
    cites the real persisted evidence IDs supplied by the graph. The Agent graph,
    tool service, audit persistence and finalization are not replaced.
    """

    _model = "e2e-runtime-fake"
    _capabilities = ModelCapabilities(
        tool_calling=True,
        parallel_tool_calls=False,
        max_output_tokens=1024,
    )

    @property
    def model(self) -> str:
        return self._model

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def chat_completion(
        self,
        request: LLMRequest,
        *,
        attempt_guard: AttemptGuard | None = None,
    ) -> LLMResponse:
        permit = await attempt_guard.before_attempt(60.0) if attempt_guard is not None else None
        payload = _verifier_payload(request) if _is_verifier(request) else PLAN_PAYLOAD
        usage = ProviderTokenUsage(
            input_tokens=120,
            output_tokens=30,
            total_tokens=150,
            usage_reported=True,
        )
        response = LLMResponse(
            model=self._model,
            request_id="e2e-runtime-fake",
            content=json.dumps(payload, ensure_ascii=False),
            finish_reason="stop",
            usage=usage,
        )
        if attempt_guard is not None and permit is not None:
            await attempt_guard.after_attempt(permit, usage, request_id=response.request_id)
        return response

    async def aclose(self) -> None:
        return None


def _is_verifier(request: LLMRequest) -> bool:
    return any(
        message.content and SEMANTIC_VERIFIER_MARKER in message.content
        for message in request.messages
    )


def _verifier_payload(request: LLMRequest) -> dict[str, Any]:
    user = next(
        (message.content for message in reversed(request.messages) if message.role == "user"),
        None,
    )
    if user is None or "{" not in user:
        raise AssertionError("runtime fake verifier received no JSON prompt")
    payload = json.loads(user[user.index("{") :])
    data = payload["evidence_catalog_data"]
    current = data["current_steps"]
    if not current:
        raise AssertionError("runtime fake verifier has no current steps")
    evidence: list[dict[str, str]] = [{"kind": "step", "id": current[0]["id"]}]
    succeeded = [
        result for result in data.get("tool_results", []) if result.get("outcome") == "succeeded"
    ]
    if not succeeded:
        raise AssertionError("runtime fake verifier has no successful tool result")
    evidence.append({"kind": "tool_result", "id": succeeded[0]["id"]})
    return {
        "status": "target_achieved",
        "summary": "真实 Graph 与工具执行验证通过：calculator 返回 5187。",
        "unmet_criteria": [],
        "failure_reason": None,
        "evidence": evidence,
        "replannable": False,
        "answer_basis": ["calculator 的真实持久化结果为 5187，满足验收标准。"],
    }


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        return probe.connect_ex((HOST, port)) == 0


async def _build_app(settings: Settings) -> tuple[Any, Database, CheckpointManager]:
    database = Database(settings)
    checkpoints = CheckpointManager(settings)
    await checkpoints.start()
    provider = RuntimeFakeProvider()
    handler = GraphExecutionHandler(
        settings=settings,
        session_factory=database.session_factory,
        checkpoints=checkpoints,
        provider=provider,
        registry=build_default_registry(),
    )
    components = RuntimeComponents(
        handler=handler,
        finalization=FinalizationService(database.session_factory),
        approvals=ApprovalService(
            session_factory=database.session_factory,
            approval_ttl_seconds=settings.approval_ttl_seconds,
        ),
    )
    app = create_app(settings, runtime_components=components)
    return app, database, checkpoints


async def _cleanup(database: Database, checkpoints: CheckpointManager) -> None:
    await checkpoints.close()
    await database.dispose()


async def _serve(settings: Settings) -> None:
    """Build and serve on the same event loop so asyncpg pools stay loop-bound."""
    app, database, checkpoints = await _build_app(settings)
    config = uvicorn.Config(app, host=HOST, port=PORT, log_level="warning")
    uvicorn_server = uvicorn.Server(config)
    try:
        await uvicorn_server.serve()
    finally:
        await _cleanup(database, checkpoints)


def main() -> int:
    if _port_in_use(PORT):
        print(f"Refusing to start: {HOST}:{PORT} is already in use.", file=sys.stderr)
        return 1

    data_dir = tempfile.mkdtemp(prefix="tf_e2e_pg_")
    server = pgserver.get_server(data_dir)
    database_url = server.get_uri().replace("postgresql://", "postgresql+asyncpg://", 1)
    redis = FakeRedisServer()
    redis.start()
    redis_url = f"redis://{HOST}:{redis.port}/0"

    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": database_url,
            "REDIS_URL": redis_url,
            "JWT_SECRET_KEY": JWT_SECRET,
            "ENVIRONMENT": "test",
            "DEBUG": "false",
            "RATE_LIMIT_ENABLED": "false",
            "CORS_ORIGINS": "http://127.0.0.1:5174,http://localhost:5174",
        }
    )
    _run_alembic(database_url, env)

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=database_url,
        redis_url=redis_url,
        jwt_secret_key=JWT_SECRET,
        environment="test",
        debug=False,
        rate_limit_enabled=False,
        cors_origins="http://127.0.0.1:5174,http://localhost:5174",
        runtime_enabled=True,
        checkpoint_enabled=True,
        checkpoint_setup_on_startup=True,
        recovery_enabled=False,
        qwen_enabled=False,
    )

    try:
        asyncio.run(_serve(settings))
        return 0
    finally:
        redis.close()
        server.cleanup()
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())