"""Batch E-2 admission contract tests (H-02 to H-08).

Every task-create request goes through the real FastAPI route, the real
Authentication dependency, TaskService and the real isolated PostgreSQL engine.
No TaskService, TaskRepository or AdmissionService is mocked.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import Counter

from sqlalchemy import select, text

from app.agent.coordinator import ExecutionCoordinator
from app.core.admission import ADMISSION_LOCK_NAMESPACE, GLOBAL_TASK_ADMISSION_KEY
from app.models.conversation import Conversation
from app.models.user import User
from app.providers.fake import FakeProvider
from app.services.finalization import FinalizationService
from tests.capacity.support.db import CapacityRun
from tests.capacity.support.http import (
    CapacityTaskClient,
    ConcurrencyProbe,
    capacity_app_settings,
    capacity_http_app,
    create_task_http,
    db_counts,
    environment_payload,
    outcome_from_response,
    pool_snapshot,
    provision_capacity_users,
    task_id_from_response,
    wait_for_task_status,
    write_evidence,
)
from tests.capacity.support.loadgen import (
    LoadPlan,
    LoadRequest,
    build_load_plan,
    run_load,
)
from tests.integration.test_agent_graph_db import (
    _handler,
    _plan_payload,
    _response,
    _step_payload,
)


def _counts_for(statuses: list[int]) -> dict[str, int]:
    counter = Counter(statuses)
    return {
        "201": counter[201],
        "429": counter[429],
        "503": counter[503],
        "other": sum(value for code, value in counter.items() if code not in {201, 429, 503}),
    }


async def test_h02_single_user_pending_limit(capacity_run: CapacityRun) -> None:
    async with capacity_http_app(capacity_run) as (app, client, settings):
        users = await provision_capacity_users(capacity_run, count=1, settings=settings)
        plan = build_load_plan(
            run_id=capacity_run.run_id,
            user_count=1,
            total_requests=20,
            seed=2026120602,
            per_user_concurrency=20,
        )
        probe = ConcurrencyProbe()
        summary = await run_load(
            plan,
            CapacityTaskClient(client, users, probe),
            global_concurrency=20,
            request_timeout_seconds=30.0,
            postgres_version=capacity_run.postgres_version,
        )
        counts = await db_counts(capacity_run, user_ids=[users[0].user_id])

        assert summary.stats.success == 10
        assert summary.stats.code_42903 == 10
        assert summary.stats.code_42904 == 0
        assert summary.stats.code_50301 == 0
        assert summary.stats.other_5xx == 0
        assert summary.stats.timeout == 0
        assert summary.stats.exception == 0
        assert summary.stats.skipped == 0
        assert counts == {
            "tasks": 10,
            "pending_tasks": 10,
            "completed_tasks": 0,
            "runs": 10,
            "user_messages": 10,
            "task_statuses": {"pending": 10},
        }

        payload = summary.as_dict()
        payload["database_counts"] = counts
        payload["concurrency"] = probe.snapshot()
        payload["pool"] = pool_snapshot(app.state.db.engine)
        write_evidence(
            capacity_run,
            summary=summary,
            payload=payload,
            db_counts_payload=counts,
            environment=environment_payload(capacity_run, settings, load=summary.load),
        )


def _h03_plan(run_id: str) -> LoadPlan:
    """Ten users fill the global cap, then the eleventh user is rejected by 42904."""
    requests: list[LoadRequest] = []
    index = 0
    for _round in range(10):
        for user_index in range(10):
            requests.append(
                LoadRequest(
                    index=index,
                    user_index=user_index,
                    user_key=f"u{user_index:04d}",
                    request_type="create",
                )
            )
            index += 1
    for _ in range(10):
        requests.append(
            LoadRequest(
                index=index,
                user_index=10,
                user_key="u0010",
                request_type="create",
            )
        )
        index += 1
    return LoadPlan(
        run_id=run_id,
        seed=2026120603,
        user_count=11,
        per_user_concurrency=10,
        request_type="create",
        requests=tuple(requests),
    )


async def test_h03_global_pending_limit(capacity_run: CapacityRun) -> None:
    async with capacity_http_app(capacity_run) as (app, client, settings):
        users = await provision_capacity_users(capacity_run, count=11, settings=settings)
        probe = ConcurrencyProbe()
        summary = await run_load(
            _h03_plan(capacity_run.run_id),
            CapacityTaskClient(client, users, probe),
            global_concurrency=10,
            request_timeout_seconds=30.0,
            postgres_version=capacity_run.postgres_version,
        )
        counts = await db_counts(
            capacity_run,
            user_ids=[user.user_id for user in users],
        )

        assert summary.stats.success == 100
        assert summary.stats.code_42904 == 10
        assert summary.stats.code_42903 == 0
        assert summary.stats.code_50301 == 0
        assert summary.stats.other_5xx == 0
        assert summary.stats.timeout == 0
        assert summary.stats.exception == 0
        assert summary.stats.skipped == 0
        assert counts["tasks"] == 100
        assert counts["pending_tasks"] == 100
        assert counts["runs"] == 100
        assert counts["user_messages"] == 100

        payload = summary.as_dict()
        payload["database_counts"] = counts
        payload["concurrency"] = probe.snapshot()
        payload["pool"] = pool_snapshot(app.state.db.engine)
        write_evidence(
            capacity_run,
            summary=summary,
            payload=payload,
            db_counts_payload=counts,
            environment=environment_payload(capacity_run, settings, load=summary.load),
        )


class GatedFakeProvider(FakeProvider):
    """Block every planner call until the test releases the gate."""

    def __init__(self, responses):  # type: ignore[no-untyped-def]
        super().__init__(responses)
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def chat_completion(self, request, *, attempt_guard=None):  # type: ignore[no-untyped-def]
        self.calls += 1
        if self.calls >= 3:
            self.started.set()
        await self.release.wait()
        return await super().chat_completion(request, attempt_guard=attempt_guard)


async def test_h04_executing_limit_precedes_pending_limits(
    capacity_run: CapacityRun,
) -> None:
    async with capacity_http_app(capacity_run) as (app, client, settings):
        users = await provision_capacity_users(capacity_run, count=1, settings=settings)
        user = users[0]
        task_ids: list[uuid.UUID] = []
        for index in range(3):
            response = await create_task_http(
                client,
                user,
                objective=f"h04-runtime-{index}",
                timeout=30.0,
            )
            assert response.status_code == 201
            task_id = task_id_from_response(response)
            assert task_id is not None
            task_ids.append(task_id)

        provider = GatedFakeProvider(
            [_response(_plan_payload([_step_payload("calc")])) for _ in range(3)]
        )
        handler = _handler(
            graph_settings=settings,
            session_factory=app.state.db.session_factory,
            checkpoint_manager=app.state.checkpoints,
            provider=provider,
        )
        coordinator = ExecutionCoordinator(
            settings=settings,
            session_factory=app.state.db.session_factory,
            handler=handler,
            finalization=FinalizationService(app.state.db.session_factory),
        )
        await coordinator.start()
        try:
            await wait_for_task_status(
                capacity_run,
                task_ids,
                expected="running",
                count=3,
                timeout_seconds=20.0,
            )
            await asyncio.wait_for(provider.started.wait(), timeout=20.0)

            fourth = await create_task_http(
                client,
                user,
                objective="h04-fourth",
                timeout=30.0,
            )
            assert fourth.status_code == 429
            assert outcome_from_response(fourth).business_code == 42902

            provider.release.set()
            await wait_for_task_status(
                capacity_run,
                task_ids,
                expected="completed",
                count=3,
                timeout_seconds=30.0,
            )
        finally:
            provider.release.set()
            report = await coordinator.stop()
        assert report.clean
        assert provider.calls == 3
        counts = await db_counts(capacity_run, user_ids=[user.user_id])
        assert counts["tasks"] == 3
        assert counts["completed_tasks"] == 3
        assert counts["runs"] == 3
        assert counts["user_messages"] == 3

        payload = {
            "capacity_run_id": capacity_run.run_id,
            "test": "H-04",
            "fourth_status": fourth.status_code,
            "fourth_business_code": outcome_from_response(fourth).business_code,
            "provider_calls": provider.calls,
            "database_counts": counts,
        }
        write_evidence(
            capacity_run,
            payload=payload,
            db_counts_payload=counts,
            environment=environment_payload(capacity_run, settings),
        )


async def test_h05_idempotent_concurrent_replay(capacity_run: CapacityRun) -> None:
    async with capacity_http_app(capacity_run) as (app, client, settings):
        users = await provision_capacity_users(capacity_run, count=1, settings=settings)
        user = users[0]
        key = f"h05-{capacity_run.run_id}"

        async def replay() -> tuple[int, int | None, uuid.UUID | None]:
            response = await create_task_http(
                client,
                user,
                objective="h05-same-fingerprint",
                idempotency_key=key,
                timeout=30.0,
            )
            return (
                response.status_code,
                outcome_from_response(response).business_code,
                task_id_from_response(response),
            )

        results = await asyncio.gather(*(replay() for _ in range(20)))
        statuses = [status for status, _code, _task_id in results]
        task_ids = {task_id for _status, _code, task_id in results if task_id is not None}
        assert statuses == [201] * 20
        assert all(code == 0 for _status, code, _task_id in results)
        assert len(task_ids) == 1

        counts = await db_counts(capacity_run, user_ids=[user.user_id])
        assert counts["tasks"] == 1
        assert counts["pending_tasks"] == 1
        assert counts["runs"] == 1
        assert counts["user_messages"] == 1

        conflict = await create_task_http(
            client,
            user,
            objective="h05-different-fingerprint",
            idempotency_key=key,
            timeout=30.0,
        )
        assert conflict.status_code == 409
        assert outcome_from_response(conflict).business_code == 40904
        after_conflict = await db_counts(capacity_run, user_ids=[user.user_id])
        assert after_conflict == counts

        payload = {
            "capacity_run_id": capacity_run.run_id,
            "test": "H-05",
            "status_counts": _counts_for(statuses),
            "unique_task_ids": [str(task_id) for task_id in task_ids],
            "conflict_status": conflict.status_code,
            "conflict_business_code": outcome_from_response(conflict).business_code,
            "database_counts": counts,
        }
        write_evidence(
            capacity_run,
            payload=payload,
            db_counts_payload=counts,
            environment=environment_payload(capacity_run, settings),
        )


async def test_h06_global_advisory_lock_wait_and_recovery(
    capacity_run: CapacityRun,
) -> None:
    async with capacity_http_app(capacity_run) as (app, client, settings):
        users = await provision_capacity_users(capacity_run, count=1, settings=settings)
        user = users[0]

        async with capacity_run.database.engine.begin() as connection:
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(:namespace, :key)"),
                {
                    "namespace": ADMISSION_LOCK_NAMESPACE,
                    "key": GLOBAL_TASK_ADMISSION_KEY,
                },
            )
            started = time.perf_counter()
            failed = await create_task_http(
                client,
                user,
                objective="h06-locked",
                timeout=5.0,
            )
            elapsed = time.perf_counter() - started
            assert failed.status_code == 503
            assert outcome_from_response(failed).business_code == 50301
            assert 1.5 <= elapsed <= 5.5
            failed_counts = await db_counts(capacity_run, user_ids=[user.user_id])
            assert failed_counts["tasks"] == 0
            assert failed_counts["runs"] == 0
            assert failed_counts["user_messages"] == 0

        recovered = await create_task_http(
            client,
            user,
            objective="h06-recovered",
            timeout=30.0,
        )
        assert recovered.status_code == 201
        recovered_counts = await db_counts(capacity_run, user_ids=[user.user_id])
        assert recovered_counts["tasks"] == 1
        assert recovered_counts["runs"] == 1
        assert recovered_counts["user_messages"] == 1

        payload = {
            "capacity_run_id": capacity_run.run_id,
            "test": "H-06",
            "lock_wait_ms": round(elapsed * 1000.0, 3),
            "failed_status": failed.status_code,
            "failed_business_code": outcome_from_response(failed).business_code,
            "failed_counts": failed_counts,
            "recovered_status": recovered.status_code,
            "database_counts": recovered_counts,
        }
        write_evidence(
            capacity_run,
            payload=payload,
            db_counts_payload=recovered_counts,
            environment=environment_payload(capacity_run, settings),
        )


async def test_h07_row_lock_contention_and_recovery(capacity_run: CapacityRun) -> None:
    async with capacity_http_app(capacity_run) as (app, client, settings):
        users = await provision_capacity_users(capacity_run, count=2, settings=settings)
        user_lock_user, conversation_lock_user = users

        async with capacity_run.database.engine.begin() as connection:
            await connection.execute(
                select(User.id).where(User.id == user_lock_user.user_id).with_for_update()
            )
            started = time.perf_counter()
            user_lock_failed = await create_task_http(
                client,
                user_lock_user,
                objective="h07-user-row-lock",
                timeout=5.0,
            )
            user_lock_elapsed = time.perf_counter() - started
            assert user_lock_failed.status_code == 503
            assert outcome_from_response(user_lock_failed).business_code == 50301
            assert 1.5 <= user_lock_elapsed <= 5.5
            user_lock_counts = await db_counts(capacity_run, user_ids=[user_lock_user.user_id])
            assert user_lock_counts["tasks"] == 0
            assert user_lock_counts["runs"] == 0
            assert user_lock_counts["user_messages"] == 0

        user_lock_recovered = await create_task_http(
            client,
            user_lock_user,
            objective="h07-user-row-lock-recovered",
            timeout=30.0,
        )
        assert user_lock_recovered.status_code == 201

        async with capacity_run.database.engine.begin() as connection:
            await connection.execute(
                select(Conversation.id)
                .where(Conversation.id == conversation_lock_user.conversation_id)
                .with_for_update()
            )
            started = time.perf_counter()
            conversation_lock_failed = await create_task_http(
                client,
                conversation_lock_user,
                objective="h07-conversation-row-lock",
                timeout=5.0,
            )
            conversation_lock_elapsed = time.perf_counter() - started
            assert conversation_lock_failed.status_code == 503
            assert outcome_from_response(conversation_lock_failed).business_code == 50301
            assert 1.5 <= conversation_lock_elapsed <= 5.5
            conversation_lock_counts = await db_counts(
                capacity_run, user_ids=[conversation_lock_user.user_id]
            )
            assert conversation_lock_counts["tasks"] == 0
            assert conversation_lock_counts["runs"] == 0
            assert conversation_lock_counts["user_messages"] == 0

        conversation_lock_recovered = await create_task_http(
            client,
            conversation_lock_user,
            objective="h07-conversation-row-lock-recovered",
            timeout=30.0,
        )
        assert conversation_lock_recovered.status_code == 201
        recovered_counts = await db_counts(
            capacity_run,
            user_ids=[user_lock_user.user_id, conversation_lock_user.user_id],
        )
        assert recovered_counts["tasks"] == 2
        assert recovered_counts["runs"] == 2
        assert recovered_counts["user_messages"] == 2

        payload = {
            "capacity_run_id": capacity_run.run_id,
            "test": "H-07",
            "user_lock_wait_ms": round(user_lock_elapsed * 1000.0, 3),
            "conversation_lock_wait_ms": round(conversation_lock_elapsed * 1000.0, 3),
            "user_lock_status": user_lock_failed.status_code,
            "conversation_lock_status": conversation_lock_failed.status_code,
            "business_codes": [
                outcome_from_response(user_lock_failed).business_code,
                outcome_from_response(conversation_lock_failed).business_code,
            ],
            "database_counts": recovered_counts,
        }
        write_evidence(
            capacity_run,
            payload=payload,
            db_counts_payload=recovered_counts,
            environment=environment_payload(capacity_run, settings),
        )


async def test_h08_connection_pool_reuse_and_transaction_settings(
    capacity_run: CapacityRun,
) -> None:
    settings = capacity_app_settings(capacity_run)
    backend_pids: list[int] = []
    checks: list[dict[str, object]] = []
    for _ in range(10):
        async with capacity_run.database.engine.connect() as connection:
            isolation = (await connection.execute(text("SHOW transaction_isolation"))).scalar_one()
            statement_timeout = (
                await connection.execute(text("SHOW statement_timeout"))
            ).scalar_one()
            lock_timeout = (await connection.execute(text("SHOW lock_timeout"))).scalar_one()
            pid = (await connection.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        backend_pids.append(int(pid))
        checks.append(
            {
                "isolation": str(isolation),
                "statement_timeout": str(statement_timeout),
                "lock_timeout": str(lock_timeout),
                "pid": int(pid),
            }
        )

    assert len(set(backend_pids)) < len(backend_pids)
    assert all(check["isolation"] == "read committed" for check in checks)
    assert all(check["statement_timeout"] == "5s" for check in checks)
    assert all(check["lock_timeout"] == "2s" for check in checks)

    payload = {
        "capacity_run_id": capacity_run.run_id,
        "test": "H-08",
        "checks": checks,
        "unique_backend_pids": sorted(set(backend_pids)),
        "reused": len(set(backend_pids)) < len(backend_pids),
    }
    write_evidence(
        capacity_run,
        payload=payload,
        environment=environment_payload(capacity_run, settings),
    )
