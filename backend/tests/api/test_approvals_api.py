"""Approval API 验收（查询、决策、隔离、幂等、过期、并发）。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.approval import Approval
from app.models.execution_run import ExecutionRun
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.models.tool_call import ToolCall
from app.repositories.tool_call import ToolCallRepository

APPROVALS = "/api/v1/approvals"


async def _auth(client: AsyncClient) -> tuple[dict[str, str], uuid.UUID]:
    email = f"approval-{uuid.uuid4().hex[:8]}@example.com"
    assert (
        await client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "Password123", "nickname": "u"},
        )
    ).status_code == 201
    login = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Password123"}
    )
    assert login.status_code == 200
    data = login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["id"])


async def _seed_approval(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    headers: dict[str, str],
    user_id: uuid.UUID,
    expired: bool = False,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    task_response = await client.post(
        "/api/v1/tasks", json={"objective": "审批验收"}, headers=headers
    )
    assert task_response.status_code == 201
    task_id = uuid.UUID(task_response.json()["data"]["id"])
    async with session_factory() as session:
        task = await session.get(Task, task_id)
        run = (
            await session.execute(select(ExecutionRun).where(ExecutionRun.task_id == task_id))
        ).scalar_one()
        assert task is not None
        task.status = "waiting_approval"
        run.status = "waiting_approval"
        await session.commit()
        run_id = run.id

    async with session_factory() as session:
        call = await ToolCallRepository(session).create(
            run_id=run_id,
            logical_call_id="approval-step",
            tool_name="calculator",
            request_hash="c" * 64,
            input_params={"expression": "2+2", "internal_secret": "hidden"},
            status="pending",
            risk_level="medium",
            requires_approval=True,
        )
        call_id = call.id
        now = datetime.now(UTC)
        approval = Approval(
            task_id=task_id,
            run_id=run_id,
            user_id=user_id,
            tool_call_id=call_id,
            approval_type="tool",
            title="执行计算",
            description="需要审批的计算",
            risk_level="medium",
            request_data={
                "tool_name": "calculator",
                "logical_call_id": "approval-step",
                "request_hash": "c" * 64,
            },
            request_hash="c" * 64,
            status="pending",
            expires_at=(now - timedelta(minutes=5)) if expired else (now + timedelta(minutes=5)),
            created_at=now - timedelta(minutes=10) if expired else now,
        )
        session.add(approval)
        await session.commit()
        return approval.id, task_id, call_id


async def test_list_and_decision_are_user_scoped_and_sanitized(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, owner_id = await _auth(client)
    attacker, _ = await _auth(client)
    approval_id, task_id, call_id = await _seed_approval(
        client, session_factory, headers=owner, user_id=owner_id
    )

    listing = await client.get(APPROVALS, headers=owner)
    assert listing.status_code == 200
    data = listing.json()["data"]
    assert data["total"] == 1
    item = data["items"][0]
    assert set(item) == {
        "id",
        "task_id",
        "title",
        "description",
        "risk_level",
        "request_data",
        "status",
        "expires_at",
        "created_at",
    }
    assert item["task_id"] == str(task_id)
    assert item["status"] == "pending"
    assert item["request_data"] == {
        "tool_name": "calculator",
        "logical_call_id": "approval-step",
        "risk_level": "medium",
        "parameters": {"expression": "2+2"},
    }
    assert "request_hash" not in str(item["request_data"])
    assert "hidden" not in str(item["request_data"])

    attacker_list = await client.get(APPROVALS, headers=attacker)
    assert attacker_list.status_code == 200 and attacker_list.json()["data"]["total"] == 0
    denied = await client.post(f"{APPROVALS}/{approval_id}/approve", headers=attacker)
    assert denied.status_code == 404
    assert denied.json()["code"] == 40401

    pending_detail = await client.get(f"{APPROVALS}/{approval_id}", headers=owner)
    assert pending_detail.status_code == 200
    assert pending_detail.json()["data"]["status"] == "pending"
    assert pending_detail.json()["data"]["decided_at"] is None
    assert (await client.get(f"{APPROVALS}/{approval_id}", headers=attacker)).status_code == 404

    approved = await client.post(
        f"{APPROVALS}/{approval_id}/approve",
        json={"reason": "安全"},
        headers=owner,
    )
    assert approved.status_code == 200
    body = approved.json()["data"]
    assert body["status"] == "approved" and body["id"] == str(approval_id)
    assert set(body) == {"id", "status", "decided_at"}

    async with session_factory() as session:
        approval = await session.get(Approval, approval_id)
        call = await session.get(ToolCall, call_id)
        assert approval is not None
        started = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(TaskEvent)
                    .where(
                        TaskEvent.run_id == approval.run_id,
                        TaskEvent.event_type == "tool_call_started",
                    )
                )
            ).scalar_one()
        )
    assert approval is not None and approval.status == "approved"
    assert call is not None and call.status == "pending"
    assert started == 0

    decided_detail = await client.get(f"{APPROVALS}/{approval_id}", headers=owner)
    assert decided_detail.status_code == 200
    decided = decided_detail.json()["data"]
    assert decided["status"] == "approved"
    assert decided["decided_at"] is not None
    assert decided["decision_reason"] == "安全"

    repeated = await client.post(f"{APPROVALS}/{approval_id}/approve", headers=owner)
    assert repeated.status_code == 200
    assert repeated.json()["data"]["status"] == "approved"
    conflict = await client.post(f"{APPROVALS}/{approval_id}/reject", headers=owner)
    assert conflict.status_code == 409
    assert conflict.json()["code"] == 40902


async def test_reject_and_expired_approval(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, owner_id = await _auth(client)
    rejection_id, _, _ = await _seed_approval(
        client, session_factory, headers=owner, user_id=owner_id
    )
    rejected = await client.post(
        f"{APPROVALS}/{rejection_id}/reject",
        json={"reason": "风险"},
        headers=owner,
    )
    assert rejected.status_code == 200
    assert rejected.json()["data"]["status"] == "rejected"
    repeated = await client.post(f"{APPROVALS}/{rejection_id}/reject", headers=owner)
    assert repeated.status_code == 200
    assert repeated.json()["data"]["status"] == "rejected"

    expired_id, _, _ = await _seed_approval(
        client, session_factory, headers=owner, user_id=owner_id, expired=True
    )
    expired = await client.post(f"{APPROVALS}/{expired_id}/approve", headers=owner)
    assert expired.status_code == 409
    assert expired.json()["code"] == 40902
    async with session_factory() as session:
        row = await session.get(Approval, expired_id)
    assert row is not None and row.status == "expired"


async def test_cancelled_task_cannot_be_approved(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, owner_id = await _auth(client)
    approval_id, task_id, _ = await _seed_approval(
        client, session_factory, headers=owner, user_id=owner_id
    )
    cancelled = await client.post(f"/api/v1/tasks/{task_id}/cancel", headers=owner)
    assert cancelled.status_code == 200
    response = await client.post(f"{APPROVALS}/{approval_id}/approve", headers=owner)
    assert response.status_code == 409
    async with session_factory() as session:
        row = await session.get(Approval, approval_id)
    assert row is not None and row.status == "rejected"


async def test_validation_and_concurrent_decisions(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    owner, owner_id = await _auth(client)
    invalid_status = await client.get(APPROVALS, params={"status": "hacked"}, headers=owner)
    assert invalid_status.status_code == 422
    assert (
        await client.get(APPROVALS, params={"page_size": 101}, headers=owner)
    ).status_code == 422
    assert (await client.get(APPROVALS)).status_code == 401

    approval_id, _, _ = await _seed_approval(
        client, session_factory, headers=owner, user_id=owner_id
    )
    extra = await client.post(
        f"{APPROVALS}/{approval_id}/approve",
        json={"resume": {"status": "approved"}},
        headers=owner,
    )
    assert extra.status_code == 422

    async def decide(path: str) -> int:
        response = await client.post(path, headers=owner)
        return response.status_code

    statuses = await asyncio.gather(
        decide(f"{APPROVALS}/{approval_id}/approve"),
        decide(f"{APPROVALS}/{approval_id}/reject"),
    )
    assert sorted(statuses) == [200, 409]
    async with session_factory() as session:
        row = await session.get(Approval, approval_id)
    assert row is not None and row.status in ("approved", "rejected")
