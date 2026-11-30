"""Start an isolated TaskForge backend for Playwright E2E runs.

- Real embedded PostgreSQL via pgserver (no shared database).
- Minimal in-process Redis RESP server (backend only PINGs Redis in readiness).
- Alembic migrations run against the isolated database.
- Runtime, Qwen, checkpoint and rate limiting are disabled; no model calls.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import FrameType

import pgserver

BACKEND_DIR = Path(__file__).resolve().parents[3] / "backend"
FRONTEND_DIR = Path(__file__).resolve().parents[2]
TEST_RESULTS_DIR = FRONTEND_DIR / "test-results"
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
HOST = "127.0.0.1"
# Dedicated E2E ports: the real local dev services may still be running on 8000/5173.
PORT = int(os.environ.get("E2E_MAIN_BACKEND_PORT", "8100"))
WEB_PORT = int(os.environ.get("E2E_MAIN_WEB_PORT", "5273"))
JWT_SECRET = "e2e-secret-0123456789abcdef0123456789abcdef"


def _parse_command(buffer: bytes) -> tuple[list[bytes], int] | None:
    if not buffer.startswith(b"*"):
        end = buffer.find(b"\r\n")
        if end < 0:
            return None
        return [buffer[:end]], end + 2
    end = buffer.find(b"\r\n")
    if end < 0:
        return None
    try:
        count = int(buffer[1:end])
    except ValueError:
        return None
    position = end + 2
    parts: list[bytes] = []
    for _ in range(count):
        if position >= len(buffer) or buffer[position : position + 1] != b"$":
            return None
        line_end = buffer.find(b"\r\n", position)
        if line_end < 0:
            return None
        try:
            length = int(buffer[position + 1 : line_end])
        except ValueError:
            return None
        start = line_end + 2
        if len(buffer) < start + length + 2:
            return None
        parts.append(buffer[start : start + length])
        position = start + length + 2
    return parts, position


class FakeRedisServer:
    """Only the commands needed by redis-py's connection and PING."""

    def __init__(self) -> None:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind((HOST, 0))
        self._socket.listen(16)
        self._stop = threading.Event()
        self.port = self._socket.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(connection,), daemon=True).start()

    def _handle(self, connection: socket.socket) -> None:
        buffer = b""
        try:
            while not self._stop.is_set():
                chunk = connection.recv(4096)
                if not chunk:
                    return
                buffer += chunk
                while True:
                    parsed = _parse_command(buffer)
                    if parsed is None:
                        break
                    parts, consumed = parsed
                    buffer = buffer[consumed:]
                    command = parts[0].upper() if parts else b""
                    if command == b"PING":
                        connection.sendall(b"+PONG\r\n")
                    elif command in {b"AUTH", b"CLIENT", b"SELECT", b"SET"}:
                        connection.sendall(b"+OK\r\n")
                    else:
                        connection.sendall(b"+OK\r\n")
        except OSError:
            return
        finally:
            try:
                connection.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._socket.close()
        except OSError:
            pass


def _run_alembic(database_url: str, env: dict[str, str]) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "alembic upgrade failed:\n"
            f"stdout:\n{result.stdout}\n"
            f"stderr:\n{result.stderr}"
        )
    print(f"E2E database migrated: {database_url.split('@')[-1]}", flush=True)


def _wait_for_backend(deadline_seconds: float = 90.0) -> None:
    deadline = time.time() + deadline_seconds
    url = f"http://{HOST}:{PORT}/health/live"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(0.5)
    raise RuntimeError("E2E backend did not become ready in time")


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        return probe.connect_ex((HOST, port)) == 0


def _run_id() -> str:
    value = os.environ.get("E2E_RUN_ID", "").strip()
    if not RUN_ID_PATTERN.fullmatch(value):
        raise RuntimeError("E2E_RUN_ID 缺失或格式非法")
    return value


def _manifest_path(run_id: str) -> Path:
    return TEST_RESULTS_DIR / f"e2e-run-{run_id}-main.json"


def _write_manifest(
    run_id: str,
    data_dir: str,
    db_url_file: Path | None,
    backend_pid: int | None,
) -> None:
    TEST_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": run_id,
        "role": "main",
        "data_dir": data_dir,
        "db_url_file": str(db_url_file) if db_url_file is not None else None,
        "backend_pid": backend_pid,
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
    db_url_file = TEST_RESULTS_DIR / f"e2e-db-url-{run_id}.txt"
    server = None
    redis = None
    process: subprocess.Popen[bytes] | None = None
    try:
        _write_manifest(run_id, data_dir, db_url_file, None)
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
                "TASKFORGE_RUNTIME_ENABLED": "false",
                "TASKFORGE_RECOVERY_ENABLED": "false",
                "TASKFORGE_CHECKPOINT_ENABLED": "false",
                "TASKFORGE_CHECKPOINT_SETUP_ON_STARTUP": "false",
                "TASKFORGE_QWEN_ENABLED": "false",
                "TASKFORGE_QWEN_INTEGRATION_TEST_ENABLED": "false",
            }
        )
        # Drop any inherited Qwen credential fields; the isolated E2E backend
        # must not even hold a real key in memory.
        for name in list(env):
            if name.startswith("TASKFORGE_QWEN_"):
                env.pop(name, None)

        _run_alembic(database_url, env)
        TEST_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        db_url_file.write_text(database_url, encoding="utf-8")

        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                HOST,
                "--port",
                str(PORT),
                "--log-level",
                "warning",
            ],
            cwd=BACKEND_DIR,
            env=env,
        )
        _write_manifest(run_id, data_dir, db_url_file, process.pid)

        def _terminate(signum: int, _frame: FrameType | None) -> None:
            raise SystemExit(128 + signum)

        signal.signal(signal.SIGTERM, _terminate)
        signal.signal(signal.SIGINT, _terminate)

        _wait_for_backend()
        print(f"E2E backend ready at http://{HOST}:{PORT}", flush=True)
        return process.wait()
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        db_url_file.unlink(missing_ok=True)
        if redis is not None:
            redis.close()
        if server is not None:
            server.cleanup()
        shutil.rmtree(data_dir, ignore_errors=True)
        _manifest_path(run_id).unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())