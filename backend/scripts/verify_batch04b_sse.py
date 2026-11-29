"""Batch 04-B 真实 Uvicorn + 真实 PostgreSQL HTTP 流式验收。

不调用真实千问：Provider 使用进程内 FakeProvider；工具为 calculator 与验收用
approval_tool。脚本创建唯一命名的临时数据库，执行 Alembic 与 Checkpoint 初始化，
在 127.0.0.1 的临时端口启动真实 Uvicorn，使用 httpx 增量读取 text/event-stream。

覆盖：注册/登录、Conversation/Task、Runtime 自动执行、公开事件增量接收、
工具安全结果、主动断开、断开期间继续执行、Last-Event-ID 续传、内部事件隔离、
审批请求/决策、用户隔离、成功/失败/取消终态、最终 assistant Message 一致性、
心跳、慢客户端与每用户连接上限、终态关闭、重放不重复写消息。
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import socket
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    _selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if _selector_policy is not None:
        asyncio.set_event_loop_policy(_selector_policy())
    for _stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(_stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from scripts.verify_batch03b_agent_graph import (  # noqa: E402
    AcceptanceReport,
    _handler,
    _plan_payload,
    _response,
    _run_module,
    _step_payload,
)
from scripts.verify_batch03d_approval_recovery import _ApprovalTool  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.agent.checkpoint import CheckpointManager  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.database import Database  # noqa: E402
from app.main import create_app  # noqa: E402
from app.providers.fake import FakeProvider  # noqa: E402
from app.tools.registry import build_default_registry  # noqa: E402

BASE = "/api/v1"
FORBIDDEN_MARKERS = (
    "budget_initialized",
    "llm_attempt_reserved",
    "llm_attempt_confirmed",
    "replan_started",
    "verification_completed",
    "assistant_message_created",
    "run_resumed",
    "execution_owner",
    "lease_generation",
    "lease_expires_at",
    "thread_id",
    "request_hash",
    "input_fingerprint",
    "attempt_id",
    "raw_response",
    "system prompt",
)


async def _create_temp_database(settings: Settings) -> tuple[str, str]:
    """本轮唯一命名的隔离临时库；只使用 04-B 前缀。"""
    name = f"taskforge_04b_{uuid.uuid4().hex[:12]}"
    admin_url = make_url(settings.database_url).set(database="postgres")
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await engine.dispose()
    temp_url = make_url(settings.database_url).set(database=name)
    return name, temp_url.render_as_string(hide_password=False)


async def _drop_temp_database(settings: Settings, name: str) -> None:
    admin_url = make_url(settings.database_url).set(database="postgres")
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        await engine.dispose()


@dataclass(frozen=True)
class Frame:
    sequence: int | None
    event: str | None
    data: dict[str, Any] | None
    comment: str | None


@dataclass
class Collected:
    frames: list[Frame] = field(default_factory=list)
    raw: list[str] = field(default_factory=list)

    @property
    def business(self) -> list[Frame]:
        return [frame for frame in self.frames if frame.event is not None]

    @property
    def events(self) -> list[str]:
        return [frame.event or "" for frame in self.business]


async def _auth(client: httpx.AsyncClient, prefix: str) -> tuple[dict[str, str], str]:
    email = f"{prefix}-{uuid.uuid4().hex[:10]}@example.com"
    register = await client.post(
        f"{BASE}/auth/register",
        json={"email": email, "password": "Password123", "nickname": "SSE 验收"},
    )
    assert register.status_code == 201, register.text
    login = await client.post(
        f"{BASE}/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200, login.text
    data = login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, data["user"]["id"]


async def _create_conversation(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    response = await client.post(
        f"{BASE}/conversations", json={"title": "SSE 验收"}, headers=headers
    )
    assert response.status_code == 201, response.text
    return str(response.json()["data"]["id"])


async def _create_task(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    *,
    conversation_id: str,
    objective: str,
) -> str:
    response = await client.post(
        f"{BASE}/tasks",
        json={"objective": objective, "conversation_id": conversation_id},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["data"]["id"])


async def _task(client: httpx.AsyncClient, headers: dict[str, str], task_id: str) -> dict[str, Any]:
    response = await client.get(f"{BASE}/tasks/{task_id}", headers=headers)
    assert response.status_code == 200, response.text
    return dict(response.json()["data"])


async def _wait_task(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    task_id: str,
    expected: set[str],
    *,
    wait_seconds: float = 30,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + wait_seconds
    while True:
        data = await _task(client, headers, task_id)
        if data["status"] in expected:
            return data
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"task did not reach {expected}: {data['status']}")
        await asyncio.sleep(0.1)


async def _run_id(client: httpx.AsyncClient, headers: dict[str, str], task_id: str) -> str:
    response = await client.get(f"{BASE}/tasks/{task_id}/runs", headers=headers)
    assert response.status_code == 200, response.text
    items = response.json()["data"]["items"]
    assert items, "task has no run"
    return str(items[0]["id"])


async def _pending_approval(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    task_id: str,
    *,
    wait_seconds: float = 20,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + wait_seconds
    while True:
        response = await client.get(
            f"{BASE}/approvals", params={"status": "pending", "page_size": 100}, headers=headers
        )
        assert response.status_code == 200, response.text
        for item in response.json()["data"]["items"]:
            if item["task_id"] == task_id:
                return dict(item)
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("approval did not appear")
        await asyncio.sleep(0.1)


async def _assistant_messages(
    client: httpx.AsyncClient, headers: dict[str, str], conversation_id: str
) -> list[dict[str, Any]]:
    response = await client.get(
        f"{BASE}/conversations/{conversation_id}/messages",
        params={"page_size": 100},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return [item for item in response.json()["data"]["items"] if item["role"] == "assistant"]


def _assert_no_internal(raw: str) -> None:
    lowered = raw.lower()
    for marker in FORBIDDEN_MARKERS:
        assert marker not in lowered, f"internal marker leaked: {marker}"


@asynccontextmanager
async def _sse(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    run_id: str,
    *,
    last_event_id: int | None = None,
) -> AsyncIterator[httpx.Response]:
    request_headers = dict(headers)
    request_headers["Accept"] = "text/event-stream"
    if last_event_id is not None:
        request_headers["Last-Event-ID"] = str(last_event_id)
    async with client.stream(
        "GET",
        f"{BASE}/runs/{run_id}/stream",
        headers=request_headers,
        timeout=httpx.Timeout(10.0, read=None),
    ) as response:
        yield response


async def _iter_frames(response: httpx.Response, collected: Collected) -> AsyncIterator[Frame]:
    sequence: int | None = None
    event: str | None = None
    data_lines: list[str] = []
    comment: str | None = None
    async for line in response.aiter_lines():
        collected.raw.append(line)
        if line == "":
            if event is not None or comment is not None:
                data = json.loads("\n".join(data_lines)) if data_lines else None
                frame = Frame(sequence, event, data, comment)
                collected.frames.append(frame)
                yield frame
            sequence = None
            event = None
            data_lines = []
            comment = None
            continue
        if line.startswith(":"):
            comment = line[1:].strip()
        elif line.startswith("id: "):
            sequence = int(line[4:])
        elif line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            data_lines.append(line[6:])


async def _next_business(iterator: AsyncIterator[Frame], *, wait_seconds: float = 20) -> Frame:
    while True:
        frame = await asyncio.wait_for(iterator.__anext__(), wait_seconds)
        if frame.event is not None:
            return frame


async def _collect_until_closed(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    run_id: str,
    *,
    last_event_id: int | None = None,
    wait_seconds: float = 30,
) -> Collected:
    collected = Collected()

    async def _run() -> None:
        async with _sse(client, headers, run_id, last_event_id=last_event_id) as response:
            assert response.status_code == 200, await response.aread()
            async for _ in _iter_frames(response, collected):
                pass

    await asyncio.wait_for(_run(), wait_seconds)
    return collected


# --------------------------------------------------------------------------- scenarios
async def _scenario_normal(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    report: AcceptanceReport,
) -> tuple[str, int]:
    conversation_id = await _create_conversation(client, headers)
    task_id = await _create_task(
        client, headers, conversation_id=conversation_id, objective="计算 1+1"
    )
    run_id = await _run_id(client, headers, task_id)
    report.ok("创建 Conversation/Task/Run；HTTP SSE 端点可定位")

    collected = await _collect_until_closed(client, headers, run_id)
    events = collected.events
    assert events[0] == "task_started", events
    for required in (
        "plan_created",
        "step_started",
        "tool_call_started",
        "tool_call_completed",
        "step_completed",
    ):
        assert required in events, (required, events)
    assert events[-1] == "task_completed", events

    completed = next(frame for frame in collected.business if frame.event == "tool_call_completed")
    assert completed.data is not None
    assert completed.data["tool_name"] == "calculator"
    result = completed.data.get("result")
    assert isinstance(result, dict) and result.get("value") == 2, result
    raw = " ".join(collected.raw)
    _assert_no_internal(raw)
    report.ok("增量收到公开执行事件；内部预算/租约/验证事件未公开")

    results = await client.get(f"{BASE}/runs/{run_id}/tool-results", headers=headers)
    assert results.status_code == 200
    tool_items = results.json()["data"]["items"]
    assert tool_items and tool_items[0]["output"]["value"] == 2
    assert "raw_response" not in json.dumps(tool_items)
    report.ok("工具调用事件与工具结果 API 的安全业务结果一致")

    finished = await _wait_task(client, headers, task_id, {"completed"})
    terminal = collected.business[-1]
    assert terminal.data is not None
    assert terminal.data["final_answer"] == finished["final_answer"]
    assistant = await _assistant_messages(client, headers, conversation_id)
    assert len(assistant) == 1
    assert assistant[0]["content"] == terminal.data["final_answer"]
    report.ok("成功终态事件、Task.final_answer 与唯一 assistant Message 一致")

    # 终态 ID 已发送后重连：立即关闭且不重复终态。
    replay = await _collect_until_closed(
        client, headers, run_id, last_event_id=terminal.sequence, wait_seconds=10
    )
    assert replay.business == []
    report.ok("终态之后按 Last-Event-ID 重连不再重复发送终态")
    assert terminal.sequence is not None
    return run_id, terminal.sequence


async def _scenario_approval(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    report: AcceptanceReport,
    approval_tool: _ApprovalTool,
) -> None:
    conversation_id = await _create_conversation(client, headers)
    task_id = await _create_task(
        client, headers, conversation_id=conversation_id, objective="审批通过任务"
    )
    run_id = await _run_id(client, headers, task_id)

    collected = Collected()
    last_id: int | None = None
    requested: dict[str, Any] | None = None
    async with _sse(client, headers, run_id) as response:
        assert response.status_code == 200
        iterator = _iter_frames(response, collected)
        while requested is None:
            frame = await _next_business(iterator)
            if frame.event == "approval_requested":
                last_id = frame.sequence
                requested = frame.data
    assert requested is not None and last_id is not None
    assert requested["tool_name"] == "approval_tool"
    assert requested["risk_level"] == "medium"
    assert "request_hash" not in json.dumps(requested)
    report.ok("客户端在 approval_requested 后主动断开（等待审批）")

    approval = await _pending_approval(client, headers, task_id)
    assert approval["id"] == requested["approval_id"]
    approved = await client.post(
        f"{BASE}/approvals/{approval['id']}/approve",
        json={"reason": "SSE 验收批准"},
        headers=headers,
    )
    assert approved.status_code == 200, approved.text
    finished = await _wait_task(client, headers, task_id, {"completed"})
    assert approval_tool.executed == 1
    report.ok("客户端断开期间 Agent 继续执行；批准后任务完成")

    resumed = await _collect_until_closed(client, headers, run_id, last_event_id=last_id)
    events = resumed.events
    assert "approval_approved" in events, events
    assert events[-1] == "task_completed", events
    assert all(
        frame.sequence is not None and frame.sequence > last_id for frame in resumed.business
    )
    _assert_no_internal(" ".join(resumed.raw))
    report.ok("Last-Event-ID 续传补发审批决策与后续事件，无内部事件泄露")

    replay = await _collect_until_closed(client, headers, run_id, last_event_id=last_id)
    assert [frame.sequence for frame in resumed.business] == [
        frame.sequence for frame in replay.business
    ]
    terminal = resumed.business[-1]
    assert terminal.data is not None
    assert terminal.data["final_answer"] == finished["final_answer"]
    assistant = await _assistant_messages(client, headers, conversation_id)
    assert len(assistant) == 1
    assert assistant[0]["content"] == terminal.data["final_answer"]
    report.ok("重放事件 ID 稳定；重连不重复生成 assistant Message")


async def _scenario_reject(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    report: AcceptanceReport,
) -> None:
    conversation_id = await _create_conversation(client, headers)
    task_id = await _create_task(
        client, headers, conversation_id=conversation_id, objective="审批拒绝任务"
    )
    run_id = await _run_id(client, headers, task_id)
    collected = Collected()
    last_id: int | None = None
    async with _sse(client, headers, run_id) as response:
        assert response.status_code == 200
        iterator = _iter_frames(response, collected)
        while True:
            frame = await _next_business(iterator)
            if frame.event == "approval_requested":
                last_id = frame.sequence
                break
    assert last_id is not None
    approval = await _pending_approval(client, headers, task_id)
    rejected = await client.post(
        f"{BASE}/approvals/{approval['id']}/reject",
        json={"reason": "SSE 验收拒绝"},
        headers=headers,
    )
    assert rejected.status_code == 200, rejected.text
    failed = await _wait_task(client, headers, task_id, {"failed"})
    assert failed["status"] == "failed"

    resumed = await _collect_until_closed(client, headers, run_id, last_event_id=last_id)
    assert "approval_rejected" in resumed.events, resumed.events
    assert resumed.events[-1] == "task_failed", resumed.events
    terminal = resumed.business[-1]
    assert terminal.data is not None
    assert terminal.data["error_message"]
    _assert_no_internal(" ".join(resumed.raw))
    assistant = await _assistant_messages(client, headers, conversation_id)
    assert assistant == []
    report.ok("拒绝终态通过 SSE 公开；失败任务不写 assistant Message")


async def _scenario_cancel_and_limits(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    report: AcceptanceReport,
    app: Any,
) -> None:
    conversation_id = await _create_conversation(client, headers)
    task_id = await _create_task(
        client, headers, conversation_id=conversation_id, objective="审批中取消任务"
    )
    run_id = await _run_id(client, headers, task_id)

    collected = Collected()
    last_id: int | None = None
    async with _sse(client, headers, run_id) as main_stream:
        assert main_stream.status_code == 200
        iterator = _iter_frames(main_stream, collected)
        while True:
            frame = await _next_business(iterator)
            if frame.event == "approval_requested":
                last_id = frame.sequence
                break
        assert last_id is not None

        # 使用原始 TCP 连接承载 4 条额外连接：这样才能真实关闭底层连接，
        # 模拟浏览器/客户端断开，而不是仅释放 httpx 响应对象。
        host = str(client.base_url.host)
        port = int(client.base_url.port or 80)
        authorization = headers["Authorization"]

        async def _open_raw_sse() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
            reader, writer = await asyncio.open_connection(host, port)
            request = (
                f"GET {BASE}/runs/{run_id}/stream HTTP/1.1\r\n"
                f"Host: {host}:{port}\r\n"
                f"Authorization: {authorization}\r\n"
                "Accept: text/event-stream\r\n"
                "Connection: keep-alive\r\n\r\n"
            )
            writer.write(request.encode("ascii"))
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            status_line = head.split(b"\r\n", 1)[0]
            assert b"200" in status_line, status_line
            return reader, writer

        raw_connections: list[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = []
        try:
            for _ in range(4):
                raw_connections.append(await _open_raw_sse())
            report.ok("同一用户 5 条合法 SSE 并发连接全部建立")

            rejected = await client.get(
                f"{BASE}/runs/{run_id}/stream",
                headers={**headers, "Accept": "text/event-stream"},
            )
            assert rejected.status_code == 429, rejected.text
            report.ok("第 6 条 SSE 连接被每用户 5 条配额拒绝（HTTP 429）")

            # 慢客户端：暂停读取主连接，采样应用连接池检出数。SSE 轮询在
            # 每次 yield 前释放会话；连接池远未耗尽。精确的“悬挂点零连接”
            # 由 integration 测试 test_stream_releases_session_before_yielding 证明。
            pool_samples: list[int] = []
            for _ in range(20):
                await asyncio.sleep(0.05)
                pool = getattr(app.state.db.engine, "pool", None)
                checked_out = getattr(pool, "checkedout", lambda: 0)()
                pool_samples.append(int(checked_out))
            average = sum(pool_samples) / len(pool_samples)
            assert max(pool_samples) <= 10, pool_samples
            assert min(pool_samples) <= 2, pool_samples
            assert average <= 4.0, pool_samples
            report.ok(
                "慢客户端期间连接池检出数有界："
                f"min={min(pool_samples)} max={max(pool_samples)} avg={average:.2f}"
            )

            # 心跳：不带 id/event/data，不改变 Last-Event-ID。
            heartbeat_seen = False
            deadline = asyncio.get_running_loop().time() + 5
            while asyncio.get_running_loop().time() < deadline:
                try:
                    frame = await asyncio.wait_for(iterator.__anext__(), 1.0)
                except TimeoutError:
                    break
                if frame.comment == "heartbeat":
                    assert frame.sequence is None and frame.event is None and frame.data is None
                    heartbeat_seen = True
                    break
            assert heartbeat_seen
            report.ok("等待审批期间按配置发送心跳，且心跳不携带事件 ID")

            # 真实关闭 4 条 TCP 连接，服务端必须在有限时间内释放配额。
            for _reader, writer in raw_connections:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:  # noqa: BLE001 - 清理阶段
                    pass
            raw_connections.clear()
            released = False
            for _ in range(100):
                await asyncio.sleep(0.05)
                if app.state.sse.active_connections == 1:
                    released = True
                    break
            assert released, app.state.sse.active_connections
            reopened = _sse(client, headers, run_id)
            reopened_response = await reopened.__aenter__()
            assert reopened_response.status_code == 200, await reopened_response.aread()
            await reopened.__aexit__(None, None, None)
            report.ok("客户端真实断开后 SSE 配额在服务端释放并可重新建立连接")
        finally:
            for _reader, writer in raw_connections:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:  # noqa: BLE001 - 清理阶段
                    pass

        # 取消等待审批的任务，SSE 必须收到取消终态并关闭。
        cancelled = await client.post(f"{BASE}/tasks/{task_id}/cancel", headers=headers)
        assert cancelled.status_code == 200, cancelled.text
        await _wait_task(client, headers, task_id, {"cancelled"})
        while True:
            frame = await _next_business(iterator, wait_seconds=15)
            if frame.event == "task_cancelled":
                break
        report.ok("取消终态通过 SSE 公开，等待审批未被误判为任务结束")


async def _scenario_isolation(
    client: httpx.AsyncClient,
    attacker: dict[str, str],
    run_id: str,
    report: AcceptanceReport,
) -> None:
    response = await client.get(
        f"{BASE}/runs/{run_id}/stream",
        headers={**attacker, "Accept": "text/event-stream"},
    )
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    report.ok("跨用户 SSE 订阅在响应头之前返回 404，不泄露资源存在性")


async def _scenario_invalid_cursors(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    run_id: str,
    report: AcceptanceReport,
) -> None:
    for raw in ("abc", "-1", "1.5", "999999999"):
        response = await client.get(
            f"{BASE}/runs/{run_id}/stream",
            headers={**headers, "Last-Event-ID": raw, "Accept": "text/event-stream"},
        )
        assert response.status_code == 400, (raw, response.text)
        assert response.headers["content-type"].startswith("application/json")
    report.ok("非法/越界 Last-Event-ID 在流开始前返回 400")


class _UvicornErrorCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


async def _scenario_shutdown_with_active_stream(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    report: AcceptanceReport,
    app: Any,
    server: uvicorn.Server,
    server_task: asyncio.Task[None],
) -> bool:
    """保持一条活跃 SSE 连接时触发真实 Uvicorn graceful shutdown。"""
    conversation_id = await _create_conversation(client, headers)
    task_id = await _create_task(
        client, headers, conversation_id=conversation_id, objective="停机时活动 SSE 任务"
    )
    run_id = await _run_id(client, headers, task_id)
    collected = Collected()
    closed = asyncio.Event()

    async def _drive() -> None:
        try:
            async with _sse(client, headers, run_id) as response:
                assert response.status_code == 200
                iterator = _iter_frames(response, collected)
                while True:
                    frame = await _next_business(iterator, wait_seconds=20)
                    if frame.event == "approval_requested":
                        break
                try:
                    async for _ in iterator:
                        pass
                except Exception:  # noqa: BLE001 - 停机期间连接可能被关闭
                    pass
        finally:
            closed.set()

    stream_task = asyncio.create_task(_drive())
    deadline = asyncio.get_running_loop().time() + 20
    while not any(frame.event == "approval_requested" for frame in collected.frames):
        if stream_task.done():
            raise AssertionError("SSE stream ended before approval_requested")
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("active SSE stream did not reach approval_requested")
        await asyncio.sleep(0.05)
    report.ok("停机前建立活跃 SSE 连接（等待审批）")

    handler = signal.getsignal(signal.SIGTERM)
    used_signal = getattr(handler, "__sse_shutdown_hook__", False) is True
    assert used_signal, "Uvicorn SIGTERM handler was not wrapped by the SSE shutdown hook"
    capture = _UvicornErrorCapture()
    uvicorn_error_logger = logging.getLogger("uvicorn.error")
    uvicorn_error_logger.addHandler(capture)
    try:
        signal.raise_signal(signal.SIGTERM)
        await asyncio.sleep(0.2)

        started = asyncio.get_running_loop().time()
        await asyncio.wait_for(stream_task, 15)
        await asyncio.wait_for(server_task, 20)
        elapsed = asyncio.get_running_loop().time() - started
    finally:
        uvicorn_error_logger.removeHandler(capture)

    assert closed.is_set()
    assert app.state.sse.active_connections == 0
    assert elapsed < 10, elapsed
    assert any(frame.comment == "server_shutdown" for frame in collected.frames), collected.frames
    incomplete = [
        message for message in capture.messages if "without completing response" in message
    ]
    assert incomplete == [], incomplete
    report.ok(
        "活跃 SSE 连接期间 Uvicorn graceful shutdown 有界完成，"
        "客户端收到 : server_shutdown 且响应正常完成"
        f"（{elapsed:.2f}s，真实信号钩子={used_signal}）"
    )
    return True


# --------------------------------------------------------------------------- server
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _start_server(app: Any) -> tuple[uvicorn.Server, asyncio.Task[None], str]:
    port = _free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="on",
        access_log=False,
        # 服务端层面的最后兜底边界；应用层 SSE 钩子应远早于此完成。
        timeout_graceful_shutdown=20,
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    base_url = f"http://127.0.0.1:{port}"
    for _ in range(300):
        if server.started:
            return server, task, base_url
        if task.done():
            await task
            raise AssertionError("uvicorn exited before starting")
        await asyncio.sleep(0.05)
    raise AssertionError("uvicorn did not start")


async def main() -> int:
    base_settings = Settings()
    report = AcceptanceReport()
    temp_name: str | None = None
    checkpoints: CheckpointManager | None = None
    database: Database | None = None
    server: uvicorn.Server | None = None
    server_task: asyncio.Task[None] | None = None
    provider: FakeProvider | None = None
    signals_replaced = False
    original_sigterm: Any = None
    original_sigint: Any = None
    try:
        temp_name, temp_url = await _create_temp_database(base_settings)
        print(f"INFO temporary database created: {temp_name}")
        _run_module("alembic", "upgrade", "head", database_url=temp_url)
        _run_module("app.agent.checkpoint_cli", "setup", database_url=temp_url)
        print("INFO migrations + checkpoint schema ready")

        settings = base_settings.model_copy(
            update={
                "database_url": temp_url,
                "runtime_enabled": True,
                "recovery_enabled": True,
                "recovery_scan_interval_seconds": 0.1,
                "dispatcher_interval_seconds": 0.05,
                "lease_ttl_seconds": 5,
                "lease_heartbeat_seconds": 1.0,
                "shutdown_timeout_seconds": 10,
                "checkpoint_pool_min_size": 1,
                "checkpoint_pool_max_size": 4,
                "checkpoint_lock_timeout_seconds": 5,
                "checkpoint_statement_timeout_seconds": 30,
                "rate_limit_enabled": False,
                "log_level": "WARNING",
                # 仅验收缩短轮询/心跳；生产默认遵循冻结契约（30s 心跳）。
                "sse_poll_interval_seconds": 0.05,
                "sse_heartbeat_interval_seconds": 0.3,
                "sse_access_recheck_seconds": 0.5,
                "sse_max_connections_per_user": 5,
                "sse_max_connection_seconds": 60,
                "sse_event_batch_size": 3,
                "sse_db_error_retries": 2,
                "sse_send_timeout_seconds": 2.0,
            }
        )
        checkpoints = CheckpointManager(settings)
        await checkpoints.start()
        database = Database(settings)
        await database.check()

        approval_tool = _ApprovalTool()
        registry = build_default_registry()
        registry.register(approval_tool)
        provider = FakeProvider(
            [
                _response(_plan_payload([_step_payload("calc")])),
                _response(
                    _plan_payload([_step_payload("ask", tool_name="approval_tool", tool_args={})])
                ),
                _response(
                    _plan_payload(
                        [_step_payload("reject", tool_name="approval_tool", tool_args={})]
                    )
                ),
                _response(
                    _plan_payload(
                        [_step_payload("cancel", tool_name="approval_tool", tool_args={})]
                    )
                ),
                _response(
                    _plan_payload(
                        [_step_payload("shutdown", tool_name="approval_tool", tool_args={})]
                    )
                ),
            ]
        )
        handler = _handler(
            settings=settings,
            sessions=database.session_factory,
            checkpoints=checkpoints,
            provider=provider,
            registry=registry,
        )
        app = create_app(settings, execution_handler=handler)
        # Uvicorn 会捕获当前 SIGTERM/SIGINT 处理器作为“原始处理器”并在停机后
        # 重新 raise。先把它们替换为无害处理器，避免验收进程被重新 raise 终止。
        original_sigterm = signal.getsignal(signal.SIGTERM)
        original_sigint = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGTERM, lambda *_: None)
        signal.signal(signal.SIGINT, lambda *_: None)
        signals_replaced = True
        server, server_task, base_url = await _start_server(app)
        print(f"INFO uvicorn listening on {base_url}")

        server_stopped = False
        async with httpx.AsyncClient(
            base_url=base_url, timeout=httpx.Timeout(30.0, read=None)
        ) as client:
            owner, _ = await _auth(client, "sse-owner")
            attacker, _ = await _auth(client, "sse-attacker")
            report.ok("注册/登录；真实 JWT 可用于后续 SSE 鉴权")

            normal_run_id, terminal_id = await _scenario_normal(client, owner, report)
            await _scenario_invalid_cursors(client, owner, normal_run_id, report)
            await _scenario_approval(client, owner, report, approval_tool)
            await _scenario_reject(client, owner, report)
            await _scenario_cancel_and_limits(client, owner, report, app)
            await _scenario_isolation(client, attacker, normal_run_id, report)
            assert terminal_id > 0
            server_stopped = await _scenario_shutdown_with_active_stream(
                client, owner, report, app, server, server_task
            )
            report.ok(f"acceptance checks passed: {len(report.checks)}")

        if not server_stopped:
            server.should_exit = True
            if server_task is not None:
                await asyncio.wait_for(server_task, 30)
                report.ok("Uvicorn 正常停机；SSE 连接在停机过程中有界关闭")
        return 0
    except Exception as exc:  # noqa: BLE001 - 验收必须显式失败
        print(f"FAIL {type(exc).__name__}: {exc}")
        return 1
    finally:
        if server is not None:
            server.should_exit = True
        if server_task is not None and not server_task.done():
            try:
                await asyncio.wait_for(server_task, 30)
            except TimeoutError:
                print("WARN uvicorn shutdown timed out; cancelling server task")
                server_task.cancel()
                try:
                    await server_task
                except BaseException:  # noqa: BLE001 - 清理阶段
                    pass
            except Exception as exc:  # noqa: BLE001 - 清理阶段不掩盖主失败
                print(f"WARN uvicorn shutdown error: {type(exc).__name__}")
        if provider is not None:
            await provider.aclose()
        if database is not None:
            await database.dispose()
        if checkpoints is not None:
            await checkpoints.close()
        if temp_name is not None:
            await _drop_temp_database(base_settings, temp_name)
            print(f"INFO temporary database dropped: {temp_name}")
        if signals_replaced:
            try:
                signal.signal(signal.SIGTERM, original_sigterm)
                signal.signal(signal.SIGINT, original_sigint)
            except (ValueError, OSError):
                pass


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
