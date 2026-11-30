"""Runtime-enabled isolated backend for the 04-C-2 real execution acceptance.

This starts the real FastAPI app, real PostgreSQL (pgserver), real Alembic
schema, real checkpoints, real coordinator and real Agent graph. Only the
external LLM transport is replaced by a deterministic in-process provider;
Qwen is never called. Runtime stays isolated on port 8101 and uses a
run-owned temporary database directory (``tf_e2e_pg_<run_id>_``).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

import pgserver
import uvicorn
from pydantic import BaseModel, ConfigDict, Field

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
from app.tools.base import BaseTool  # noqa: E402
from app.tools.calculator import CalculatorTool  # noqa: E402
from app.tools.current_time import CurrentTimeTool  # noqa: E402
from app.tools.registry import ToolRegistry  # noqa: E402
from app.tools.schemas import ToolContext, ToolDefinition, ToolResult  # noqa: E402
from run_backend import FakeRedisServer, _run_alembic  # noqa: E402

FRONTEND_DIR = Path(__file__).resolve().parents[2]
TEST_RESULTS_DIR = FRONTEND_DIR / "test-results"
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,80}$")

# psycopg 的异步连接池不支持 Windows 默认的 ProactorEventLoop；
# 真实 Checkpoint 必须在 Selector 事件循环上运行。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

HOST = "127.0.0.1"
# Dedicated E2E ports: never inherit the real Qwen dev Runtime on 8000/5173.
PORT = int(os.environ.get("E2E_RUNTIME_BACKEND_PORT", "8101"))
WEB_PORT = int(os.environ.get("E2E_RUNTIME_WEB_PORT", "5274"))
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

MULTI_STEP_PLAN_PAYLOAD: dict[str, object] = {
    "steps": [
        {
            "id": "calc_a",
            "name": "计算 A",
            "description": "calculator 计算 1+1",
            "tool_name": "calculator",
            "tool_args": {"expression": "1+1"},
            "depends_on": [],
            "completion_criteria": ["返回 2"],
        },
        {
            "id": "calc_b",
            "name": "计算 B",
            "description": "calculator 计算 2+2",
            "tool_name": "calculator",
            "tool_args": {"expression": "2+2"},
            "depends_on": [],
            "completion_criteria": ["返回 4"],
        },
        {
            "id": "calc_c",
            "name": "计算 C",
            "description": "calculator 计算 3+3，依赖 A 与 B",
            "tool_name": "calculator",
            "tool_args": {"expression": "3+3"},
            "depends_on": ["calc_a", "calc_b"],
            "completion_criteria": ["返回 6"],
        },
        {
            "id": "summary",
            "name": "汇总结论",
            "description": "依据三个持久化计算结果汇总结论",
            "tool_name": None,
            "tool_args": {},
            "depends_on": ["calc_c"],
            "completion_criteria": ["引用真实工具证据"],
        },
    ],
    "acceptance_criteria": ["三个计算结果依次为 2、4、6，且答案引用真实证据"],
}

# Test-only marker: the Planner prompt contains the objective; this string
# selects the approval plan. It never reaches production code or the real Qwen.
APPROVAL_OBJECTIVE_MARKER = "需要人工审批的受控工具"
SLOW_OBJECTIVE_MARKER = "慢速实时验收"
MULTI_STEP_OBJECTIVE_MARKER = "多步骤综合验收"
RUNNING_CANCEL_OBJECTIVE_MARKER = "运行中取消验收"
APPROVAL_PLAN_PAYLOAD: dict[str, object] = {
    "steps": [
        {
            "id": "approval_step",
            "name": "请求审批并执行受控工具",
            "description": "调用仅存在于测试装配中的 test_approval_tool，无外部副作用。",
            "tool_name": "test_approval_tool",
            "tool_args": {"value": "approved-test-value"},
            "depends_on": [],
            "completion_criteria": ["test_approval_tool 返回 approved-test-value"],
        }
    ],
    "acceptance_criteria": ["审批通过后受控工具返回 approved-test-value"],
}


class TestApprovalParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(min_length=1, max_length=100)


class TestApprovalTool(BaseTool):
    """Test-only medium-risk tool requiring approval; no external side effects."""

    parameter_model = TestApprovalParams

    def __init__(self) -> None:
        self._definition = ToolDefinition(
            name="test_approval_tool",
            description=(
                "Test-only controlled tool that requires human approval and "
                "returns the provided value without external side effects."
            ),
            parameters_schema=TestApprovalParams.model_json_schema(),
            returns_schema={
                "type": "object",
                "properties": {
                    "value": {"type": "string"},
                    "executed": {"type": "boolean"},
                    "tool": {"type": "string"},
                },
                "required": ["value", "executed", "tool"],
            },
            risk_level="medium",
            timeout_seconds=5,
            supports_idempotency=True,
            requires_approval=True,
            has_external_side_effects=False,
            max_retries=1,
            version="1.0.0",
        )

    @property
    def definition(self) -> ToolDefinition:
        return self._definition

    async def execute(self, params: BaseModel, context: ToolContext) -> ToolResult:
        if not isinstance(params, TestApprovalParams):
            raise TypeError("test_approval_tool 参数类型不正确")
        return ToolResult(
            outcome="succeeded",
            data={
                "value": params.value,
                "executed": True,
                "tool": "test_approval_tool",
            },
        )


def build_runtime_registry() -> ToolRegistry:
    """Only this isolated E2E assembly registers the test approval tool."""
    return ToolRegistry([CalculatorTool(), CurrentTimeTool(), TestApprovalTool()])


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
        verifier = _is_verifier(request)
        if not verifier:
            objective = _objective_text(request)
            if RUNNING_CANCEL_OBJECTIVE_MARKER in objective:
                # Deterministic barrier: the real Run is running while planning
                # is blocked. The test cancels the Task; handler cancellation
                # aborts this await and must not write a success terminal.
                await asyncio.Event().wait()
            # Keep the real "running" phase observable for SSE/UI acceptance.
            # Only the external model transport is delayed; graph/tools are real.
            await asyncio.sleep(4.0 if SLOW_OBJECTIVE_MARKER in objective else 1.0)
        payload = _verifier_payload(request) if verifier else _plan_payload(request)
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


def _objective_text(request: LLMRequest) -> str:
    return "\n".join(message.content or "" for message in request.messages)


def _plan_payload(request: LLMRequest) -> dict[str, object]:
    """Select the deterministic plan from the objective, never from tool input."""
    objective = _objective_text(request)
    if APPROVAL_OBJECTIVE_MARKER in objective:
        return APPROVAL_PLAN_PAYLOAD
    if MULTI_STEP_OBJECTIVE_MARKER in objective:
        return MULTI_STEP_PLAN_PAYLOAD
    return PLAN_PAYLOAD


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
        "summary": "真实 Graph 与工具执行验证通过：持久化工具证据满足验收条件。",
        "unmet_criteria": [],
        "failure_reason": None,
        "evidence": evidence,
        "replannable": False,
        "answer_basis": ["工具的真实持久化结果满足验收标准。"],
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
        registry=build_runtime_registry(),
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


def _run_id() -> str:
    value = os.environ.get("E2E_RUN_ID", "").strip()
    if not RUN_ID_PATTERN.fullmatch(value):
        raise RuntimeError("E2E_RUN_ID 缺失或格式非法")
    return value


def _manifest_path(run_id: str) -> Path:
    return TEST_RESULTS_DIR / f"e2e-run-{run_id}-runtime.json"


def _write_manifest(run_id: str, data_dir: str) -> None:
    TEST_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": run_id,
        "role": "runtime",
        "data_dir": data_dir,
        "db_url_file": None,
        "backend_pid": os.getpid(),
    }
    target = _manifest_path(run_id)
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)


def main() -> int:
    try:
        run_id = _run_id()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if _port_in_use(PORT):
        print(f"Refusing to start: {HOST}:{PORT} is already in use.", file=sys.stderr)
        return 1

    data_dir = tempfile.mkdtemp(prefix=f"tf_e2e_pg_{run_id}_")
    server = None
    redis = None
    try:
        _write_manifest(run_id, data_dir)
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
                "CORS_ORIGINS": f"http://127.0.0.1:{WEB_PORT},http://localhost:{WEB_PORT}",
            }
        )
        for name in list(env):
            if name.startswith("TASKFORGE_QWEN_"):
                env.pop(name, None)
        _run_alembic(database_url, env)

        settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            database_url=database_url,
            redis_url=redis_url,
            jwt_secret_key=JWT_SECRET,
            environment="test",
            debug=False,
            rate_limit_enabled=False,
            cors_origins=f"http://127.0.0.1:{WEB_PORT},http://localhost:{WEB_PORT}",
            runtime_enabled=True,
            checkpoint_enabled=True,
            checkpoint_setup_on_startup=True,
            recovery_enabled=True,
            recovery_scan_interval_seconds=0.5,
            dispatcher_interval_seconds=0.2,
            lease_ttl_seconds=3,
            lease_heartbeat_seconds=1.0,
            approval_ttl_seconds=600,
            sse_poll_interval_seconds=0.2,
            sse_heartbeat_interval_seconds=1.0,
            sse_access_recheck_seconds=0.5,
            sse_max_connection_seconds=6,
            sse_send_timeout_seconds=2.0,
            qwen_enabled=False,
        )

        asyncio.run(_serve(settings))
        return 0
    finally:
        if redis is not None:
            redis.close()
        if server is not None:
            server.cleanup()
        shutil.rmtree(data_dir, ignore_errors=True)
        _manifest_path(run_id).unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())