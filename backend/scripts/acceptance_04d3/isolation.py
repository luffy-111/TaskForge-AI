"""Minimal isolated service launch orchestration for 04-D-3 acceptance.

This is acceptance tooling only. It starts a real pgserver PostgreSQL, applies
Alembic, initializes the official checkpoint schema, starts a local RESP double
for readiness, assembles the real Runtime with the acceptance-budgeted Provider,
and serves the real FastAPI app on an isolated port. It never reads backend/.env.
Local acceptance always points the Provider at a caller-supplied local HTTP
service; a non-local endpoint additionally requires explicit real authorization,
an authorized open ledger, and a key supplied through secure process input.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pgserver
import uvicorn
from pydantic import SecretStr
from scripts.acceptance_04d3.context import ExecutionIdentity, current_identity  # noqa: F401
from scripts.acceptance_04d3.handler import AcceptanceExecutionHandler
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.provider import AcceptanceBudgetedProvider
from scripts.acceptance_04d3.resources import owned_data_dir
from scripts.acceptance_04d3.transport import AuditedTransport

from app.agent.checkpoint import CheckpointManager
from app.agent.runtime import GraphExecutionHandler
from app.agent.runtime_factory import RuntimeComponents
from app.core.config import Settings
from app.core.database import Database
from app.main import create_app
from app.providers.factory import build_provider
from app.services.approval import ApprovalService
from app.services.finalization import FinalizationService
from app.tools.registry import build_default_registry

HOST = "127.0.0.1"
JWT_SECRET = "acceptance-04d3-local-secret-0123456789abcdef"
SYNTHETIC_KEY = "synthetic-acceptance-key-do-not-log"
MODEL = "qwen3.7-plus"
PLAN_PATH = "/chat/completions"


def resolve_provider_key(provider_base_url: str, real_execution_authorized: bool) -> str:
    """Return the Provider key without ever logging or persisting it.

    Local acceptance endpoints always use the synthetic key. A non-local
    endpoint requires explicit real authorization plus a key supplied through
    secure process input; missing input fails closed.
    """
    host = httpx.URL(provider_base_url).host
    if host in {"127.0.0.1", "localhost"}:
        return SYNTHETIC_KEY
    if not real_execution_authorized:
        raise RuntimeError("non-local Provider endpoint requires explicit real authorization")
    key = os.environ.get("TF_D3_QWEN_API_KEY", "")
    if not key:
        raise RuntimeError("real Provider endpoint requires TF_D3_QWEN_API_KEY from secure input")
    return key


if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


class _FakeRedis:
    """Only readiness PING; explicitly not a real Redis integration."""

    def __init__(self) -> None:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind((HOST, 0))
        self._socket.listen(16)
        self.port = self._socket.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(connection,), daemon=True).start()

    def _handle(self, connection: socket.socket) -> None:
        try:
            while not self._stop.is_set():
                data = connection.recv(4096)
                if not data:
                    return
                if b"PING" in data.upper():
                    connection.sendall(b"+PONG\r\n")
                else:
                    connection.sendall(b"+OK\r\n")
        except OSError:
            return
        finally:
            connection.close()

    def close(self) -> None:
        self._stop.set()
        self._socket.close()
        self._thread.join(timeout=2)


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        return probe.connect_ex((HOST, port)) != 0


def _run_cli(module: str, args: list[str], database_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    env["JWT_SECRET_KEY"] = JWT_SECRET
    env.pop("TASKFORGE_QWEN_API_KEY", None)
    result = subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{module} {' '.join(args)} failed: {result.stderr[-2000:]}")


@dataclass
class IsolatedServices:
    run_id: str
    backend_port: int
    web_port: int
    data_dir: Path
    database_url: str
    redis_url: str
    ledger: AcceptanceLedger
    provider: AcceptanceBudgetedProvider
    transport: AuditedTransport
    handler: AcceptanceExecutionHandler
    database: Database
    checkpoints: CheckpointManager
    app: Any
    http_client: httpx.AsyncClient | None = field(default=None)
    server: uvicorn.Server | None = field(default=None)
    thread: threading.Thread | None = field(default=None)
    frontend_process: subprocess.Popen[bytes] | None = field(default=None)
    redis: _FakeRedis | None = field(default=None)
    pg_server: Any = field(default=None)
    manifest_path: Path | None = field(default=None)

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=15)
        if self.frontend_process is not None:
            self.frontend_process.terminate()
            try:
                self.frontend_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.frontend_process.kill()
        try:
            asyncio.run(self.provider.aclose())
        except Exception:  # noqa: BLE001 - cleanup must continue
            pass
        if self.http_client is not None:
            try:
                asyncio.run(self.http_client.aclose())
            except Exception:  # noqa: BLE001 - cleanup must continue
                pass
        try:
            asyncio.run(self.checkpoints.close())
        except Exception:  # noqa: BLE001 - cleanup must continue
            pass
        try:
            asyncio.run(self.database.dispose())
        except Exception:  # noqa: BLE001 - cleanup must continue
            pass
        if self.redis is not None:
            self.redis.close()
        if self.pg_server is not None:
            self.pg_server.cleanup()
        shutil.rmtree(self.data_dir, ignore_errors=True)
        if self.manifest_path is not None:
            self.manifest_path.unlink(missing_ok=True)
        self.ledger.close()


@dataclass
class _StartupResources:
    data_dir: Path | None = None
    manifest_path: Path | None = None
    pg_server: Any = None
    redis: _FakeRedis | None = None
    ledger: AcceptanceLedger | None = None
    database: Database | None = None
    checkpoints: CheckpointManager | None = None
    http_client: httpx.AsyncClient | None = None
    server: uvicorn.Server | None = None
    thread: threading.Thread | None = None
    frontend_process: subprocess.Popen[bytes] | None = None

    def cleanup(self) -> None:
        if self.frontend_process is not None:
            self.frontend_process.terminate()
            try:
                self.frontend_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.frontend_process.kill()
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=15)
        if self.http_client is not None:
            try:
                asyncio.run(self.http_client.aclose())
            except Exception:  # noqa: BLE001 - cleanup must continue
                pass
        if self.checkpoints is not None:
            try:
                asyncio.run(self.checkpoints.close())
            except Exception:  # noqa: BLE001 - cleanup must continue
                pass
        if self.database is not None:
            try:
                asyncio.run(self.database.dispose())
            except Exception:  # noqa: BLE001 - cleanup must continue
                pass
        if self.redis is not None:
            self.redis.close()
        if self.pg_server is not None:
            self.pg_server.cleanup()
        if self.data_dir is not None:
            shutil.rmtree(self.data_dir, ignore_errors=True)
        if self.manifest_path is not None:
            self.manifest_path.unlink(missing_ok=True)
        if self.ledger is not None:
            self.ledger.close()


def start_isolated_services(
    *,
    run_id: str,
    batch_id: str,
    provider_base_url: str,
    backend_port: int = 8102,
    web_port: int = 5275,
    ledger_path: Path,
    manifest_root: Path | None = None,
    start_frontend: bool = False,
    real_execution_authorized: bool = False,
) -> IsolatedServices:
    resources = _StartupResources()
    try:
        return _start_isolated_services_impl(
            resources,
            run_id=run_id,
            batch_id=batch_id,
            provider_base_url=provider_base_url,
            backend_port=backend_port,
            web_port=web_port,
            ledger_path=ledger_path,
            manifest_root=manifest_root,
            start_frontend=start_frontend,
            real_execution_authorized=real_execution_authorized,
        )
    except BaseException:
        resources.cleanup()
        raise


def _start_isolated_services_impl(
    resources: _StartupResources,
    *,
    run_id: str,
    batch_id: str,
    provider_base_url: str,
    backend_port: int = 8102,
    web_port: int = 5275,
    ledger_path: Path,
    manifest_root: Path | None = None,
    start_frontend: bool = False,
    real_execution_authorized: bool = False,
) -> IsolatedServices:
    if not _port_free(backend_port):
        raise RuntimeError(f"backend port {backend_port} is in use; refusing to start")
    if start_frontend and not _port_free(web_port):
        raise RuntimeError(f"web port {web_port} is in use; refusing to start")
    host = httpx.URL(provider_base_url).host
    if host not in {"127.0.0.1", "localhost"} and not real_execution_authorized:
        raise RuntimeError("non-local Provider endpoint requires explicit real authorization")

    data_dir = Path(tempfile.mkdtemp(prefix=f"tf_e2e_pg_{run_id}_"))
    resources.data_dir = data_dir
    owned_data_dir(run_id, data_dir, tmp_root=data_dir.parent)
    manifest_path = None
    if manifest_root is not None:
        manifest_root.mkdir(parents=True, exist_ok=True)
        manifest_path = manifest_root / f"acceptance-04d3-{run_id}.json"
        manifest_path.write_text(
            json.dumps({"run_id": run_id, "data_dir": str(data_dir)}), encoding="utf-8"
        )
        resources.manifest_path = manifest_path

    pg_server = pgserver.get_server(str(data_dir))
    resources.pg_server = pg_server
    raw_uri = pg_server.get_uri()
    database_url = raw_uri.replace("postgresql://", "postgresql+asyncpg://", 1)
    _run_cli("alembic", ["upgrade", "head"], database_url)
    _run_cli("app.agent.checkpoint_cli", ["setup"], database_url)

    redis = _FakeRedis()
    resources.redis = redis
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=database_url,
        redis_url=f"redis://{HOST}:{redis.port}/0",
        jwt_secret_key=JWT_SECRET,
        environment="test",
        debug=False,
        rate_limit_enabled=False,
        runtime_enabled=True,
        checkpoint_enabled=True,
        checkpoint_setup_on_startup=False,
        recovery_enabled=False,
        dispatcher_interval_seconds=0.05,
        max_llm_calls=6,
        max_tokens=20_000,
        qwen_enabled=True,
        qwen_api_protocol="openai_compatible",
        qwen_base_url=provider_base_url.rsplit("/chat/completions", 1)[0],
        qwen_chat_path=PLAN_PATH,
        qwen_api_key=SecretStr(resolve_provider_key(provider_base_url, real_execution_authorized)),
        qwen_model=MODEL,
        qwen_tool_calling=True,
        qwen_max_output_tokens=512,
        qwen_timeout_seconds=10.0,
        qwen_max_retries=0,
    )

    ledger = AcceptanceLedger.open_existing(ledger_path, batch_id)
    resources.ledger = ledger
    if httpx.URL(provider_base_url).host not in {"127.0.0.1", "localhost"}:
        ledger.assert_real_execution_allowed()
    database = Database(settings)
    resources.database = database
    checkpoints = CheckpointManager(settings)
    resources.checkpoints = checkpoints
    asyncio.run(checkpoints.start())
    audited = AuditedTransport(httpx.AsyncHTTPTransport(), ledger=ledger)
    client = httpx.AsyncClient(
        transport=audited,
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(10.0),
    )
    resources.http_client = client
    inner = build_provider(settings, http_client=client)
    provider = AcceptanceBudgetedProvider(
        inner,
        ledger=ledger,
        allowed_model=MODEL,
        allowed_url=provider_base_url,
        allowed_path=PLAN_PATH,
    )
    handler = AcceptanceExecutionHandler(
        GraphExecutionHandler(
            settings=settings,
            session_factory=database.session_factory,
            checkpoints=checkpoints,
            provider=provider,
            registry=build_default_registry(),
        ),
        batch_id=batch_id,
    )
    components = RuntimeComponents(
        handler=handler,
        finalization=FinalizationService(database.session_factory),
        approvals=ApprovalService(
            session_factory=database.session_factory,
            approval_ttl_seconds=settings.approval_ttl_seconds,
        ),
        owns_provider=False,
    )
    app = create_app(settings, runtime_components=components)
    config = uvicorn.Config(app, host=HOST, port=backend_port, log_level="warning")
    server = uvicorn.Server(config)

    def _serve() -> None:
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(server.serve())

    thread = threading.Thread(target=_serve, daemon=True)
    resources.server = server
    resources.thread = thread
    thread.start()

    services = IsolatedServices(
        run_id=run_id,
        backend_port=backend_port,
        web_port=web_port,
        data_dir=data_dir,
        database_url=database_url,
        redis_url=f"redis://{HOST}:{redis.port}/0",
        ledger=ledger,
        provider=provider,
        transport=audited,
        handler=handler,
        database=database,
        checkpoints=checkpoints,
        app=app,
        http_client=client,
        server=server,
        thread=thread,
        redis=redis,
        pg_server=pg_server,
        manifest_path=manifest_path,
    )
    try:
        _wait_ready(backend_port)
        if start_frontend:
            services.frontend_process = _start_frontend(web_port, backend_port)
            resources.frontend_process = services.frontend_process
            _wait_http(web_port)
    except BaseException:
        raise
    return services


def _wait_ready(port: int) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            response = httpx.get(f"http://{HOST}:{port}/health/ready", timeout=1.0)
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise RuntimeError("backend readiness did not become available")


def _wait_http(port: int) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"http://{HOST}:{port}/", timeout=1.0).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("frontend did not become available")


def _start_frontend(web_port: int, backend_port: int) -> subprocess.Popen[bytes]:
    npm = shutil.which("npm")
    if npm is None:
        raise RuntimeError("npm is not available for frontend acceptance")
    frontend = Path(__file__).resolve().parents[3] / "frontend"
    environment = os.environ.copy()
    environment["VITE_API_PROXY_TARGET"] = f"http://{HOST}:{backend_port}"
    return subprocess.Popen(
        [npm, "run", "dev", "--", "--host", HOST, "--port", str(web_port)],
        cwd=frontend,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


async def run_smoke_scenario(base_url: str) -> dict[str, Any]:
    """Create one real task through the API and wait for its terminal state."""
    api = base_url.rstrip("/") + "/api/v1"
    email = f"acceptance-{int(time.time() * 1000)}@example.com"
    async with httpx.AsyncClient(base_url=api, timeout=60.0) as client:
        registered = await client.post(
            "/auth/register",
            json={"email": email, "password": "acceptancePass123", "nickname": "acceptance"},
        )
        if registered.status_code != 201:
            raise RuntimeError(f"acceptance registration failed: {registered.text[:500]}")
        login = await client.post(
            "/auth/login", json={"email": email, "password": "acceptancePass123"}
        )
        login.raise_for_status()
        token = login.json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        created = await client.post(
            "/tasks",
            headers={**headers, "Idempotency-Key": f"acceptance-{time.time_ns()}"},
            json={
                "objective": (
                    "请使用 calculator 计算 (128 * 36) + 579，验证计算结果，并给出最终回答。"
                )
            },
        )
        created.raise_for_status()
        task_id = created.json()["data"]["id"]
        deadline = time.monotonic() + 90
        task: dict[str, Any] = {}
        while time.monotonic() < deadline:
            response = await client.get(f"/tasks/{task_id}", headers=headers)
            response.raise_for_status()
            task = response.json()["data"]
            if task["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.2)
        if task.get("status") not in {"completed", "failed", "cancelled"}:
            raise RuntimeError("smoke task did not reach a terminal state")
        runs = (await client.get(f"/tasks/{task_id}/runs", headers=headers)).json()["data"]
        steps = (await client.get(f"/runs/{runs['items'][0]['id']}/steps", headers=headers)).json()[
            "data"
        ]
        return {
            "task_id": task_id,
            "status": task["status"],
            "final_answer": task.get("final_answer"),
            "run_id": runs["items"][0]["id"],
            "steps": steps["items"],
        }


async def run_scenario_plan(
    base_url: str, scenario_ids: list[str] | None = None
) -> list[dict[str, Any]]:
    """Run selected Q1-Q6 objectives through the real HTTP API in order.

    Q6 is a verification step over Q1/Q3 and is therefore not a separate Task.
    Execution stops after the first non-completed Task.
    """
    from scripts.acceptance_04d3.scenarios import SCENARIOS

    selected = [
        item
        for item in SCENARIOS
        if item.scenario_id != "Q6" and (scenario_ids is None or item.scenario_id in scenario_ids)
    ]
    api = base_url.rstrip("/") + "/api/v1"
    email = f"acceptance-{int(time.time() * 1000)}@example.com"
    results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(base_url=api, timeout=60.0) as client:
        registered = await client.post(
            "/auth/register",
            json={"email": email, "password": "acceptancePass123", "nickname": "acceptance"},
        )
        if registered.status_code != 201:
            raise RuntimeError(f"acceptance registration failed: {registered.text[:500]}")
        login = await client.post(
            "/auth/login", json={"email": email, "password": "acceptancePass123"}
        )
        login.raise_for_status()
        headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
        for scenario in selected:
            created = await client.post(
                "/tasks",
                headers={**headers, "Idempotency-Key": f"{scenario.scenario_id}-{time.time_ns()}"},
                json={"objective": scenario.objective},
            )
            created.raise_for_status()
            task_id = created.json()["data"]["id"]
            deadline = time.monotonic() + 90
            task: dict[str, Any] = {}
            while time.monotonic() < deadline:
                response = await client.get(f"/tasks/{task_id}", headers=headers)
                response.raise_for_status()
                task = response.json()["data"]
                if task["status"] in {"completed", "failed", "cancelled"}:
                    break
                await asyncio.sleep(0.2)
            results.append(
                {
                    "scenario_id": scenario.scenario_id,
                    "task_id": task_id,
                    "status": task.get("status", "unknown"),
                    "final_answer": task.get("final_answer"),
                }
            )
            if task.get("status") != "completed":
                break
    return results


__all__ = ["IsolatedServices", "run_scenario_plan", "run_smoke_scenario", "start_isolated_services"]
