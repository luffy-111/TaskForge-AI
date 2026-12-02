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
import psycopg
import uvicorn
from pydantic import SecretStr
from scripts.acceptance_04d3.assertions import evaluate_scenario
from scripts.acceptance_04d3.context import ExecutionIdentity, current_identity  # noqa: F401
from scripts.acceptance_04d3.diagnostics import ProviderDiagnostics
from scripts.acceptance_04d3.evidence import collect_run_evidence
from scripts.acceptance_04d3.handler import AcceptanceExecutionHandler
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.policy import REAL_QWEN_MAX_OUTPUT_TOKENS
from scripts.acceptance_04d3.provider import AcceptanceBudgetedProvider
from scripts.acceptance_04d3.resources import cleanup_owned_data_dir, owned_data_dir
from scripts.acceptance_04d3.transport import AuditedTransport

from app.agent.checkpoint import CheckpointManager, build_libpq_conninfo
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
# The real acceptance run must not inherit a short local test timeout. The
# production default (Settings.qwen_timeout_seconds) is the baseline; the
# consistency test pins both values to this constant.
REAL_QWEN_TIMEOUT_SECONDS = 60.0
REAL_QWEN_MAX_RETRIES = 0


def resolve_provider_key(
    provider_base_url: str,
    real_execution_authorized: bool,
    *,
    explicit_key: str = "",
) -> str:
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
    key = explicit_key or os.environ.get("TF_D3_QWEN_API_KEY", "")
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
    env.pop("TF_D3_QWEN_API_KEY", None)
    result = subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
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
    provider_diagnostics: ProviderDiagnostics
    provider_max_output_tokens: int
    provider_timeout_seconds: float
    provider_max_retries: int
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
    retain_on_stop: bool = False
    _stopped: bool = field(default=False, init=False, repr=False)
    _retained: bool = field(default=False, init=False, repr=False)

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=15)
            if self.thread.is_alive():
                raise RuntimeError("acceptance Uvicorn thread did not exit")
        if self.frontend_process is not None:
            _stop_frontend(self.frontend_process)
        if self.redis is not None:
            self.redis.close()
        if self.pg_server is not None:
            self.pg_server.cleanup()
        if self.retain_on_stop:
            self._retained = True
            self.ledger.close()
            return
        shutil.rmtree(self.data_dir, ignore_errors=True)
        if self.manifest_path is not None:
            self.manifest_path.unlink(missing_ok=True)
        self.ledger.close()

    def cleanup_retained(self) -> None:
        """Explicitly remove only the retained data directory of this run."""
        if not self._retained:
            raise RuntimeError("no retained acceptance data for this run")
        cleanup_owned_data_dir(self.run_id, self.data_dir)
        if self.manifest_path is not None:
            self.manifest_path.unlink(missing_ok=True)
        self._retained = False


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
            _stop_frontend(self.frontend_process)
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=15)
        else:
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
    retain_on_stop: bool = False,
    qwen_max_output_tokens: int = REAL_QWEN_MAX_OUTPUT_TOKENS,
    qwen_timeout_seconds: float = REAL_QWEN_TIMEOUT_SECONDS,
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
            retain_on_stop=retain_on_stop,
            qwen_max_output_tokens=qwen_max_output_tokens,
            qwen_timeout_seconds=qwen_timeout_seconds,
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
    retain_on_stop: bool = False,
    qwen_max_output_tokens: int = REAL_QWEN_MAX_OUTPUT_TOKENS,
    qwen_timeout_seconds: float = REAL_QWEN_TIMEOUT_SECONDS,
) -> IsolatedServices:
    stored_key = os.environ.pop("TF_D3_QWEN_API_KEY", "")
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
        qwen_api_key=SecretStr(
            resolve_provider_key(
                provider_base_url,
                real_execution_authorized,
                explicit_key=stored_key,
            )
        ),
        qwen_model=MODEL,
        qwen_tool_calling=True,
        qwen_max_output_tokens=qwen_max_output_tokens,
        qwen_timeout_seconds=qwen_timeout_seconds,
        qwen_max_retries=REAL_QWEN_MAX_RETRIES,
    )

    ledger = AcceptanceLedger.open_existing(ledger_path, batch_id)
    resources.ledger = ledger
    if httpx.URL(provider_base_url).host not in {"127.0.0.1", "localhost"}:
        ledger.assert_real_execution_allowed()
    database = Database(settings)
    resources.database = database
    checkpoints = CheckpointManager(settings)
    resources.checkpoints = checkpoints
    diagnostics = ProviderDiagnostics()
    audited = AuditedTransport(httpx.AsyncHTTPTransport(), ledger=ledger, diagnostics=diagnostics)
    client = httpx.AsyncClient(
        transport=audited,
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(qwen_timeout_seconds),
    )
    resources.http_client = client
    inner = build_provider(settings, http_client=client)
    provider = AcceptanceBudgetedProvider(
        inner,
        ledger=ledger,
        allowed_model=MODEL,
        allowed_url=provider_base_url,
        allowed_path=PLAN_PATH,
        diagnostics=diagnostics,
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

        async def _serve_and_release() -> None:
            # All async resources used by the Runtime belong to this loop. They
            # must be started and closed here, never via a second asyncio.run().
            try:
                await checkpoints.start()
                await server.serve()
            finally:
                try:
                    await provider.aclose()
                except Exception:  # noqa: BLE001 - cleanup must continue
                    pass
                try:
                    await client.aclose()
                except Exception:  # noqa: BLE001 - cleanup must continue
                    pass
                try:
                    await checkpoints.close()
                except Exception:  # noqa: BLE001 - cleanup must continue
                    pass
                try:
                    await database.dispose()
                except Exception:  # noqa: BLE001 - cleanup must continue
                    pass

        asyncio.run(_serve_and_release())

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
        provider_diagnostics=diagnostics,
        provider_max_output_tokens=qwen_max_output_tokens,
        provider_timeout_seconds=qwen_timeout_seconds,
        provider_max_retries=REAL_QWEN_MAX_RETRIES,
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
        retain_on_stop=retain_on_stop,
    )
    try:
        _wait_ready(backend_port, database_url)
        if start_frontend:
            services.frontend_process = _start_frontend(web_port, backend_port)
            resources.frontend_process = services.frontend_process
            _wait_http(web_port)
    except BaseException:
        raise
    return services


def _wait_ready(port: int, database_url: str) -> None:
    """Wait for the ASGI app, then verify the isolated database directly.

    The app's ``/health/ready`` also probes its own checkpoint pool. The
    acceptance assembly intentionally has a second, execution-owned checkpoint
    pool, so readiness can block under load even though the ASGI loop and
    database are healthy. Liveness plus a direct SQL ping is the acceptance
    boundary; any real task still exercises the full Runtime and Checkpoint.
    """
    deadline = time.monotonic() + 120
    last = "no response"
    while time.monotonic() < deadline:
        try:
            response = httpx.get(
                f"http://{HOST}:{port}/health/live",
                timeout=5.0,
                headers={"Connection": "close"},
            )
            if response.status_code == 200:
                break
            last = f"{response.status_code} {response.text[:300]}"
        except httpx.HTTPError as exc:
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(0.5)
    else:
        raise RuntimeError(f"backend liveness did not become available; last={last}")
    try:
        with psycopg.connect(build_libpq_conninfo(database_url)) as connection:
            connection.execute("SELECT 1")
    except psycopg.Error as exc:
        raise RuntimeError("isolated PostgreSQL did not accept a readiness query") from exc


def _wait_http(port: int) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"http://{HOST}:{port}/", timeout=1.0).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("frontend did not become available")


def _stop_frontend(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def _start_frontend(web_port: int, backend_port: int) -> subprocess.Popen[bytes]:
    npm = shutil.which("npm")
    if npm is None:
        raise RuntimeError("npm is not available for frontend acceptance")
    frontend = Path(__file__).resolve().parents[3] / "frontend"
    environment = os.environ.copy()
    environment["VITE_API_PROXY_TARGET"] = f"http://{HOST}:{backend_port}"
    environment.pop("TF_D3_QWEN_API_KEY", None)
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


TERMINAL_TASK_STATUSES = {"completed", "failed", "cancelled"}
SCENARIO_TIMEOUT_SECONDS = 240.0


async def _get_data(client: httpx.AsyncClient, path: str, headers: dict[str, str]) -> Any:
    response = await client.get(path, headers=headers)
    response.raise_for_status()
    return response.json()["data"]


async def _run_evidence(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    task_id: str,
    *,
    conversation_id: str | None,
) -> dict[str, Any]:
    runs = await _get_data(client, f"/tasks/{task_id}/runs?page_size=100", headers)
    run_id = runs["items"][0]["id"]
    run = await _get_data(client, f"/runs/{run_id}", headers)
    steps = await _get_data(client, f"/runs/{run_id}/steps?page_size=100", headers)
    calls = await _get_data(client, f"/runs/{run_id}/tool-calls?page_size=100", headers)
    results = await _get_data(client, f"/runs/{run_id}/tool-results?page_size=100", headers)
    evidence: dict[str, Any] = {
        "run": run,
        "steps": steps["items"],
        "tool_calls": calls["items"],
        "tool_results": results["items"],
    }
    if conversation_id is not None:
        evidence["conversation"] = await _get_data(
            client, f"/conversations/{conversation_id}", headers
        )
        evidence["messages"] = (
            await _get_data(
                client, f"/conversations/{conversation_id}/messages?page_size=100", headers
            )
        )["items"]
    return evidence


async def run_scenario_plan(
    base_url: str,
    scenario_ids: list[str] | None = None,
    *,
    with_conversation: bool = True,
    database_url: str | None = None,
    account_email: str | None = None,
    account_password: str | None = None,
) -> list[dict[str, Any]]:
    """Run selected Q1-Q6 objectives through the real HTTP API in order.

    Q6 is a verification step over Q1 and is therefore not a separate Task. The
    first selected scenario receives a real Conversation when enabled. Execution
    stops after the first non-completed Task, preserving the budget ledger.
    """
    from scripts.acceptance_04d3.scenarios import SCENARIOS

    selected = [
        item
        for item in SCENARIOS
        if item.scenario_id != "Q6" and (scenario_ids is None or item.scenario_id in scenario_ids)
    ]
    api = base_url.rstrip("/") + "/api/v1"
    email = account_email or f"acceptance-{int(time.time() * 1000)}@example.com"
    password = account_password or "acceptancePass123"
    results: list[dict[str, Any]] = []
    conversation_id: str | None = None
    conversation_scenario: str | None = None
    async with httpx.AsyncClient(base_url=api, timeout=60.0) as client:
        registered = await client.post(
            "/auth/register",
            json={"email": email, "password": password, "nickname": "acceptance"},
        )
        if registered.status_code != 201:
            raise RuntimeError(f"acceptance registration failed: {registered.text[:500]}")
        login = await client.post("/auth/login", json={"email": email, "password": password})
        login.raise_for_status()
        headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
        if with_conversation and selected:
            created_conversation = await client.post(
                "/conversations",
                headers=headers,
                json={"title": f"04-D-3-W {selected[0].scenario_id}"},
            )
            created_conversation.raise_for_status()
            conversation_id = created_conversation.json()["data"]["id"]
            conversation_scenario = selected[0].scenario_id
        for scenario in selected:
            payload: dict[str, Any] = {"objective": scenario.objective}
            if conversation_id is not None and scenario.scenario_id == conversation_scenario:
                payload["conversation_id"] = conversation_id
            created = await client.post(
                "/tasks",
                headers={**headers, "Idempotency-Key": f"{scenario.scenario_id}-{time.time_ns()}"},
                json=payload,
            )
            created.raise_for_status()
            task_id = created.json()["data"]["id"]
            deadline = time.monotonic() + SCENARIO_TIMEOUT_SECONDS
            task: dict[str, Any] = {}
            while time.monotonic() < deadline:
                response = await client.get(f"/tasks/{task_id}", headers=headers)
                response.raise_for_status()
                task = response.json()["data"]
                if task["status"] in TERMINAL_TASK_STATUSES:
                    break
                await asyncio.sleep(0.5)
            evidence = await _run_evidence(
                client,
                headers,
                task_id,
                conversation_id=(
                    conversation_id if scenario.scenario_id == conversation_scenario else None
                ),
            )
            result = {
                "scenario_id": scenario.scenario_id,
                "objective": scenario.objective,
                "task_id": task_id,
                "status": task.get("status", "unknown"),
                "final_answer": task.get("final_answer"),
                "task": task,
                **evidence,
            }
            if database_url is not None:
                result["database"] = await collect_run_evidence(
                    database_url,
                    task_id=task_id,
                    run_id=evidence["run"]["id"],
                    conversation_id=(
                        conversation_id if scenario.scenario_id == conversation_scenario else None
                    ),
                )
            result["acceptance"] = evaluate_scenario(result)
            results.append(result)
            if task.get("status") != "completed" or result["acceptance"]["verdict"] != "PASS":
                break
    if conversation_id is not None and conversation_scenario in {"Q1", "Q3"}:
        q1 = next((item for item in results if item["scenario_id"] == conversation_scenario), None)
        if q1 is not None:
            messages = q1.get("messages", [])
            assistants = [item for item in messages if item.get("role") == "assistant"]
            matched = bool(assistants) and assistants[-1].get("content") == q1.get("final_answer")
            q6_result = {
                "scenario_id": "Q6",
                "status": "PASS" if matched else "PARTIAL",
                "task_id": q1["task_id"],
                "conversation_id": conversation_id,
                "user_messages": [item for item in messages if item.get("role") == "user"],
                "assistant_messages": assistants,
                "assistant_matches_final_answer": matched,
            }
            q6_result["acceptance"] = evaluate_scenario(q6_result)
            results.append(q6_result)
    return results


__all__ = [
    "IsolatedServices",
    "REAL_QWEN_MAX_RETRIES",
    "REAL_QWEN_TIMEOUT_SECONDS",
    "run_scenario_plan",
    "run_smoke_scenario",
    "start_isolated_services",
]
