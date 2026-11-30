"""任务 API 验收（认证、状态、隔离、取消、幂等）。"""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.execution_run import ExecutionRun

TASKS = "/api/v1/tasks"


async def _auth(client: AsyncClient) -> tuple[dict[str, str], str]:
    email = f"task-{uuid.uuid4().hex[:8]}@example.com"
    register = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Password123", "nickname": "u"},
    )
    assert register.status_code == 201
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200
    data = login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, data["user"]["id"]


async def _create_task(
    client: AsyncClient, headers: dict[str, str], objective: str = "分析任务", **extra: object
) -> dict[str, object]:
    response = await client.post(TASKS, json={"objective": objective, **extra}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["data"]  # type: ignore[no-any-return]


async def test_requires_authentication(client: AsyncClient) -> None:
    assert (await client.get(TASKS)).status_code == 401
    assert (await client.post(TASKS, json={"objective": "x"})).status_code == 401
    assert (await client.get(f"{TASKS}/{uuid.uuid4()}")).status_code == 401
    assert (await client.post(f"{TASKS}/{uuid.uuid4()}/cancel")).status_code == 401


async def test_create_task_creates_one_pending_run(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    headers, _ = await _auth(client)
    data = await _create_task(client, headers, "生成季度报告")
    assert data["status"] == "pending"
    assert data["objective"] == "生成季度报告"

    async with session_factory() as session:
        runs = (await session.execute(select(ExecutionRun))).scalars().all()
    # Phase 02 Batch 01: Task creation also creates exactly one pending Run.
    # It does not start execution; Coordinator/heartbeat are later batches.
    assert len(runs) == 1
    assert runs[0].task_id == uuid.UUID(str(data["id"]))
    assert runs[0].status == "pending"
    assert runs[0].run_number == 1
    assert runs[0].thread_id.startswith(f"tf-{data['id']}-")

    detail = await client.get(f"{TASKS}/{data['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["data"]["total_cost"] is None
    assert detail.json()["data"]["cost_status"] == "unknown"


async def test_create_task_validation(client: AsyncClient) -> None:
    headers, _ = await _auth(client)
    blank = await client.post(TASKS, json={"objective": "   "}, headers=headers)
    assert blank.status_code == 422
    too_long = await client.post(TASKS, json={"objective": "x" * 16001}, headers=headers)
    assert too_long.status_code == 422
    invalid_conversation = await client.post(
        TASKS,
        json={"objective": "x", "conversation_id": str(uuid.uuid4())},
        headers=headers,
    )
    assert invalid_conversation.status_code == 404


async def test_task_conversation_isolation(client: AsyncClient) -> None:
    owner, _ = await _auth(client)
    attacker, _ = await _auth(client)
    conversation = await client.post(
        "/api/v1/conversations", json={"title": "owner"}, headers=owner
    )
    conversation_id = conversation.json()["data"]["id"]

    response = await client.post(
        TASKS,
        json={"objective": "steal", "conversation_id": conversation_id},
        headers=attacker,
    )
    assert response.status_code == 404
    assert response.json()["code"] == 40401


async def test_list_and_detail_isolation(client: AsyncClient) -> None:
    owner, _ = await _auth(client)
    attacker, _ = await _auth(client)
    first = await _create_task(client, owner, "owner-1")
    await _create_task(client, owner, "owner-2")
    await _create_task(client, attacker, "attacker-1")

    listing = await client.get(TASKS, params={"page": 1, "page_size": 1}, headers=owner)
    data = listing.json()["data"]
    assert data["total"] == 2 and len(data["items"]) == 1

    filtered = await client.get(TASKS, params={"status": "pending"}, headers=owner)
    assert filtered.json()["data"]["total"] == 2

    detail = await client.get(f"{TASKS}/{first['id']}", headers=owner)
    assert detail.status_code == 200
    assert detail.json()["data"]["status"] == "pending"

    denied = await client.get(f"{TASKS}/{first['id']}", headers=attacker)
    assert denied.status_code == 404
    assert denied.json()["code"] == 40401

    missing = await client.get(f"{TASKS}/{uuid.uuid4()}", headers=owner)
    assert missing.status_code == 404


async def test_cancel_pending_and_repeat(client: AsyncClient) -> None:
    headers, _ = await _auth(client)
    task = await _create_task(client, headers)

    cancelled = await client.post(f"{TASKS}/{task['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["data"]["status"] == "cancelled"

    repeat = await client.post(f"{TASKS}/{task['id']}/cancel", headers=headers)
    assert repeat.status_code == 409
    assert repeat.json()["code"] == 40902

    detail = await client.get(f"{TASKS}/{task['id']}", headers=headers)
    assert detail.json()["data"]["status"] == "cancelled"


async def test_cross_user_cancel_denied(client: AsyncClient) -> None:
    owner, _ = await _auth(client)
    attacker, _ = await _auth(client)
    task = await _create_task(client, owner)

    denied = await client.post(f"{TASKS}/{task['id']}/cancel", headers=attacker)
    assert denied.status_code == 404
    assert denied.json()["code"] == 40401

    detail = await client.get(f"{TASKS}/{task['id']}", headers=owner)
    assert detail.json()["data"]["status"] == "pending"


async def test_idempotency_key_returns_same_task(client: AsyncClient) -> None:
    headers, _ = await _auth(client)
    key = str(uuid.uuid4())
    first = await client.post(
        TASKS, json={"objective": "same"}, headers={**headers, "Idempotency-Key": key}
    )
    second = await client.post(
        TASKS, json={"objective": "same"}, headers={**headers, "Idempotency-Key": key}
    )
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["data"]["id"] == second.json()["data"]["id"]


class _FakeCoordinator:
    def __init__(self) -> None:
        self.calls: list[uuid.UUID] = []

    def cancel_local(self, run_id: uuid.UUID) -> bool:
        self.calls.append(run_id)
        return True


async def test_cancel_invokes_local_coordinator_when_present(client: AsyncClient) -> None:
    app = client._transport.app  # type: ignore[attr-defined]
    original = getattr(app.state, "coordinator", None)
    fake = _FakeCoordinator()
    app.state.coordinator = fake
    try:
        headers, _ = await _auth(client)
        task = await _create_task(client, headers, "local-cancel")
        runs = await client.get(f"{TASKS}/{task['id']}/runs", headers=headers)
        assert runs.status_code == 200
        run_id = uuid.UUID(runs.json()["data"]["items"][0]["id"])

        response = await client.post(f"{TASKS}/{task['id']}/cancel", headers=headers)
        assert response.status_code == 200
        assert fake.calls == [run_id]
    finally:
        app.state.coordinator = original
