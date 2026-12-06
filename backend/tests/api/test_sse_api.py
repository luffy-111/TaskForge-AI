"""SSE HTTP 接口验收：JWT、用户隔离、初始错误、重放与线格式（Batch 04-B）。"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from jose import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models.execution_run import ExecutionRun
from app.repositories.task_event import TaskEventRepository
from app.services.sse import AcquireResult

TASKS = "/api/v1/tasks"


@dataclass(frozen=True)
class Frame:
    sequence: int | None
    event: str | None
    data: dict[str, object] | None
    comment: str | None


def parse_frames(body: str) -> list[Frame]:
    frames: list[Frame] = []
    for raw in body.split("\n\n"):
        if not raw.strip():
            continue
        sequence: int | None = None
        event: str | None = None
        data_lines: list[str] = []
        comment: str | None = None
        for line in raw.split("\n"):
            if line.startswith(":"):
                comment = line[1:].strip()
            elif line.startswith("id: "):
                sequence = int(line[4:])
            elif line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data_lines.append(line[6:])
        data = json.loads("\n".join(data_lines)) if data_lines else None
        frames.append(Frame(sequence, event, data, comment))
    return frames


async def _auth(client: AsyncClient) -> tuple[dict[str, str], uuid.UUID]:
    email = f"sse-{uuid.uuid4().hex[:10]}@example.com"
    register = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Password123", "nickname": "sse"},
    )
    assert register.status_code == 201, register.text
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200, login.text
    data = login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["id"])


async def _create_task(client: AsyncClient, headers: dict[str, str]) -> uuid.UUID:
    response = await client.post(TASKS, json={"objective": "SSE 验收任务"}, headers=headers)
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["data"]["id"])


async def _run_id(
    session_factory: async_sessionmaker[AsyncSession], task_id: uuid.UUID
) -> uuid.UUID:
    async with session_factory() as session:
        run = (
            await session.execute(select(ExecutionRun).where(ExecutionRun.task_id == task_id))
        ).scalar_one()
        return run.id


async def _seed_events(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    run_id: uuid.UUID,
    events: list[tuple[str, dict[str, object] | None]],
    terminal_status: str | None = "completed",
) -> list[int]:
    sequences: list[int] = []
    async with session_factory() as session:
        repo = TaskEventRepository(session)
        for event_type, data in events:
            event = await repo.append_run_event(
                run_id=run_id,
                event_type=event_type,
                event_source="runtime",
                event_data=data,
                allow_terminal=terminal_status is not None,
            )
            sequences.append(event.sequence_number)
        if terminal_status is not None:
            run = (
                await session.execute(
                    select(ExecutionRun).where(ExecutionRun.id == run_id).with_for_update()
                )
            ).scalar_one()
            run.status = terminal_status
        await session.commit()
    return sequences


def _craft_token(
    settings: Settings,
    user_id: uuid.UUID,
    *,
    expires_in: timedelta,
    token_version: int = 0,
) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": int(now.timestamp()),
        "exp": int((now + expires_in).timestamp()),
        "jti": str(uuid.uuid4()),
        "type": "access",
        "tv": token_version,
    }
    return str(
        jwt.encode(
            payload,
            settings.jwt_secret_key.get_secret_value(),
            algorithm=settings.jwt_algorithm,
        )
    )


async def test_stream_requires_bearer_token(client: AsyncClient) -> None:
    response = await client.get(f"/api/v1/runs/{uuid.uuid4()}/stream")
    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/json")


async def test_stream_rejects_invalid_and_expired_tokens(
    client: AsyncClient, settings: Settings
) -> None:
    invalid = await client.get(
        f"/api/v1/runs/{uuid.uuid4()}/stream",
        headers={"Authorization": "Bearer not-a-token"},
    )
    assert invalid.status_code == 401

    _, user_id = await _auth(client)
    expired = _craft_token(settings, user_id, expires_in=timedelta(seconds=-5))
    response = await client.get(
        f"/api/v1/runs/{uuid.uuid4()}/stream",
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert response.status_code == 401
    assert response.json()["code"] == 40102


async def test_stream_enforces_run_ownership(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, _ = await _auth(client)
    attacker, _ = await _auth(client)
    task_id = await _create_task(client, owner)
    run_id = await _run_id(session_factory, task_id)
    await _seed_events(
        session_factory,
        run_id=run_id,
        events=[("run_completed", {"final_answer_preview": "ok", "token_usage": None})],
    )

    foreign = await client.get(f"/api/v1/runs/{run_id}/stream", headers=attacker)
    assert foreign.status_code == 404
    missing = await client.get(f"/api/v1/runs/{uuid.uuid4()}/stream", headers=owner)
    assert missing.status_code == 404


async def test_invalid_last_event_id_fails_before_streaming(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    await _seed_events(
        session_factory,
        run_id=run_id,
        events=[("run_completed", {"final_answer_preview": "ok", "token_usage": None})],
    )
    for raw in ("abc", "-1", "1.5", "+2", "999999"):
        response = await client.get(
            f"/api/v1/runs/{run_id}/stream",
            headers={**headers, "Last-Event-ID": raw},
        )
        assert response.status_code == 400, raw
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["code"] == 40001


async def test_terminal_history_replay_headers_and_filtering(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    sequences = await _seed_events(
        session_factory,
        run_id=run_id,
        events=[
            ("run_started", {"task_id": str(task_id)}),
            ("budget_initialized", {"limits": {"max_steps": 50}}),
            (
                "step_started",
                {"step_id": str(uuid.uuid4()), "logical_id": "s1", "attempt_count": 0},
            ),
            ("run_completed", {"final_answer_preview": "完成", "token_usage": None}),
        ],
    )
    response = await client.get(f"/api/v1/runs/{run_id}/stream", headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    body = response.text
    assert body.startswith("retry: ")
    assert "budget_initialized" not in body
    assert "max_steps" not in body

    business = [f for f in parse_frames(body) if f.event is not None]
    assert [f.event for f in business] == ["task_started", "step_started", "task_completed"]
    assert [f.sequence for f in business] == [sequences[0], sequences[2], sequences[3]]
    assert business[-1].data is not None
    assert business[-1].data["final_answer"] == "完成"


async def test_last_event_id_resume_and_stable_replay(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    sequences = await _seed_events(
        session_factory,
        run_id=run_id,
        events=[
            ("run_started", {"task_id": str(task_id)}),
            ("plan_created", {"plan_version": 1, "step_count": 1}),
            ("llm_attempt_reserved", {"attempt_id": "a"}),
            ("run_completed", {"final_answer_preview": "最终", "token_usage": None}),
        ],
    )
    resumed = await client.get(
        f"/api/v1/runs/{run_id}/stream",
        headers={**headers, "Last-Event-ID": str(sequences[1])},
    )
    assert resumed.status_code == 200
    business = [f for f in parse_frames(resumed.text) if f.event is not None]
    assert [f.event for f in business] == ["task_completed"]
    assert business[0].sequence == sequences[3]

    replay_a = await client.get(f"/api/v1/runs/{run_id}/stream", headers=headers)
    replay_b = await client.get(f"/api/v1/runs/{run_id}/stream", headers=headers)
    assert replay_a.text == replay_b.text


async def test_token_expiry_bounds_long_lived_stream(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    email = f"short-{uuid.uuid4().hex[:10]}@example.com"
    assert (
        await client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "Password123", "nickname": "short"},
        )
    ).status_code == 201
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    user_id = uuid.UUID(login.json()["data"]["user"]["id"])
    headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    await _seed_events(
        session_factory,
        run_id=run_id,
        events=[("run_started", {"task_id": str(task_id)})],
        terminal_status=None,
    )

    short_token = _craft_token(settings, user_id, expires_in=timedelta(seconds=1))
    response = await client.get(
        f"/api/v1/runs/{run_id}/stream",
        headers={"Authorization": f"Bearer {short_token}"},
        timeout=15,
    )
    assert response.status_code == 200
    assert ": token_expired" in response.text


async def test_openapi_registers_sse_route(client: AsyncClient) -> None:
    spec = (await client.get("/openapi.json")).json()
    path = spec["paths"]["/api/v1/runs/{run_id}/stream"]
    operation = path["get"]
    assert operation["summary"]
    assert operation.get("security")
    assert "text/event-stream" in operation["responses"]["200"]["content"]
    assert any(item["name"] == "Last-Event-ID" for item in operation["parameters"])


async def test_cors_preflight_allows_authorization_and_last_event_id(
    client: AsyncClient,
) -> None:
    response = await client.options(
        f"/api/v1/runs/{uuid.uuid4()}/stream",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization,last-event-id",
        },
    )
    assert response.status_code == 200, response.text
    allowed = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed
    assert "last-event-id" in allowed
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


async def test_cors_preflight_still_rejects_unknown_headers(
    client: AsyncClient,
) -> None:
    response = await client.options(
        f"/api/v1/runs/{uuid.uuid4()}/stream",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization,x-not-allowed",
        },
    )
    assert response.status_code == 400, response.text
    assert "headers" in response.text.lower()


def _app(client: AsyncClient) -> Any:
    transport = getattr(client, "_transport", None)
    return getattr(transport, "app", None)


async def test_auth_and_cursor_failures_do_not_consume_quota(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    await _seed_events(
        session_factory,
        run_id=run_id,
        events=[("run_completed", {"final_answer_preview": "ok", "token_usage": None})],
    )
    unauthenticated = await client.get(f"/api/v1/runs/{run_id}/stream")
    assert unauthenticated.status_code == 401
    invalid_cursor = await client.get(
        f"/api/v1/runs/{run_id}/stream",
        headers={**headers, "Last-Event-ID": "not-a-number"},
    )
    assert invalid_cursor.status_code == 400
    app = _app(client)
    assert app is not None
    assert app.state.sse.active_connections == 0


async def test_response_construction_failure_releases_quota(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: Any,
) -> None:
    import app.api.runs as runs_module

    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    await _seed_events(
        session_factory,
        run_id=run_id,
        events=[("run_completed", {"final_answer_preview": "ok", "token_usage": None})],
    )

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("response construction failed")

    monkeypatch.setattr(runs_module, "SSEResponse", _boom)
    # ASGITransport 默认会把应用异常重新抛给测试；生产环境由全局处理器返回 500。
    with pytest.raises(RuntimeError):
        await client.get(f"/api/v1/runs/{run_id}/stream", headers=headers)
    app = _app(client)
    assert app is not None
    assert app.state.sse.active_connections == 0


async def test_per_user_sse_capacity_rejection_keeps_429_contract(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, user_id = await _auth(client)
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    await _seed_events(
        session_factory,
        run_id=run_id,
        events=[("run_completed", {"final_answer_preview": "ok", "token_usage": None})],
    )
    app = _app(client)
    assert app is not None
    manager = app.state.sse
    limit = app.state.settings.sse_max_connections_per_user
    for _ in range(limit):
        assert manager.acquire(user_id) is AcquireResult.OK
    try:
        response = await client.get(f"/api/v1/runs/{run_id}/stream", headers=headers)
        assert response.status_code == 429
        assert response.json()["code"] == 42901
        assert manager.active_connections == limit
    finally:
        for _ in range(limit):
            manager.release(user_id)


async def test_global_sse_capacity_rejection_returns_503_without_registration(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    await _seed_events(
        session_factory,
        run_id=run_id,
        events=[("run_completed", {"final_answer_preview": "ok", "token_usage": None})],
    )
    app = _app(client)
    assert app is not None
    manager = app.state.sse
    per_user = app.state.settings.sse_max_connections_per_user
    holders: list[uuid.UUID] = []
    try:
        while manager.active_connections < app.state.settings.sse_max_global_connections:
            holder = uuid.uuid4()
            holders.append(holder)
            for _ in range(per_user):
                if manager.active_connections >= app.state.settings.sse_max_global_connections:
                    break
                assert manager.acquire(holder) is AcquireResult.OK
        before = manager.active_connections
        response = await client.get(f"/api/v1/runs/{run_id}/stream", headers=headers)
        assert response.status_code == 503
        assert response.json()["code"] == 50301
        assert manager.active_connections == before
    finally:
        for holder in holders:
            for _ in range(per_user):
                manager.release(holder)


async def test_global_slot_is_released_after_terminal_stream(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    await _seed_events(
        session_factory,
        run_id=run_id,
        events=[("run_completed", {"final_answer_preview": "ok", "token_usage": None})],
    )
    app = _app(client)
    assert app is not None
    manager = app.state.sse
    per_user = app.state.settings.sse_max_connections_per_user
    target = app.state.settings.sse_max_global_connections - 1
    holders: list[uuid.UUID] = []
    while manager.active_connections < target:
        holder = uuid.uuid4()
        holders.append(holder)
        for _ in range(per_user):
            if manager.active_connections >= target:
                break
            assert manager.acquire(holder) is AcquireResult.OK
    baseline = manager.active_connections
    try:
        response = await client.get(f"/api/v1/runs/{run_id}/stream", headers=headers)
        assert response.status_code == 200
        assert manager.active_connections == baseline
    finally:
        for holder in holders:
            for _ in range(per_user):
                manager.release(holder)
        assert manager.active_connections == 0


async def test_history_expired_is_explicit_finite_and_releases_quota(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    from sqlalchemy import delete

    from app.models.task_event import TaskEvent

    headers, _ = await _auth(client)
    task_id = await _create_task(client, headers)
    run_id = await _run_id(session_factory, task_id)
    sequences = await _seed_events(
        session_factory,
        run_id=run_id,
        events=[("run_completed", {"final_answer_preview": "ok", "token_usage": None})],
    )
    floor = max(sequences) + 1
    async with session_factory() as session:
        run = (
            await session.execute(select(ExecutionRun).where(ExecutionRun.id == run_id))
        ).scalar_one()
        run.event_history_floor = floor
        await session.execute(delete(TaskEvent).where(TaskEvent.run_id == run_id))
        await session.commit()

    app = _app(client)
    assert app is not None
    manager = app.state.sse
    baseline = manager.active_connections
    for last_event_id in (None, str(floor - 1), str(floor)):
        headers2 = dict(headers)
        if last_event_id is not None:
            headers2["Last-Event-ID"] = last_event_id
        response = await client.get(f"/api/v1/runs/{run_id}/stream", headers=headers2)
        assert response.status_code == 200
        frames = parse_frames(response.text)
        assert any(frame.event == "history_expired" for frame in frames)
        expired = next(frame for frame in frames if frame.event == "history_expired")
        assert expired.sequence is None
        assert expired.data == {"floor": floor}
        assert not any(
            frame.event in {"task_completed", "task_failed", "task_cancelled"} for frame in frames
        )
    assert manager.active_connections == baseline
