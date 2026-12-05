"""SSE 持久化游标、历史重放、终态与资源生命周期集成验收（Batch 04-B）。

全部使用真实 PostgreSQL 与真实 ``task_events`` 表；不使用内存事件存储。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.exceptions import NotFoundError
from app.models.conversation import Conversation
from app.models.execution_run import ExecutionRun
from app.models.message import Message
from app.models.task import Task
from app.models.task_event import TaskEvent
from app.repositories.execution_run import ExecutionRunRepository
from app.repositories.task import TaskRepository
from app.repositories.task_event import TaskEventRepository
from app.repositories.user import UserRepository
from app.services.event_query import PollResult, RunEventQueryService
from app.services.sse import (
    HEARTBEAT_FRAME,
    SERVER_SHUTDOWN_FRAME,
    AcquireResult,
    SSEConnectionManager,
    SSEPrincipal,
    SSEResponse,
    SSEStreamService,
)


@dataclass(frozen=True)
class Frame:
    sequence: int | None
    event: str | None
    data: dict[str, object] | None
    comment: str | None


def parse_frame(chunk: str) -> Frame:
    sequence: int | None = None
    event: str | None = None
    data_lines: list[str] = []
    comment: str | None = None
    for line in chunk.rstrip("\n").split("\n"):
        if line.startswith(":"):
            comment = line[1:].strip()
        elif line.startswith("id: "):
            sequence = int(line[4:])
        elif line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            data_lines.append(line[6:])
    data = json.loads("\n".join(data_lines)) if data_lines else None
    return Frame(sequence=sequence, event=event, data=data, comment=comment)


async def _seed_run(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    status: str = "running",
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, int]:
    async with session_factory() as session:
        user = await UserRepository(session).create(
            email=f"sse-{uuid.uuid4().hex}@example.com", password_hash="h", nickname=None
        )
        task = await TaskRepository(session).create(user_id=user.id, objective="SSE 验收")
        run = await ExecutionRunRepository(session).create(
            task_id=task.id, run_number=1, thread_id=str(uuid.uuid4())
        )
        run.status = status
        await session.commit()
        return user.id, task.id, run.id, user.token_version


async def _append(
    session_factory: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    events: list[tuple[str, dict[str, object] | None]],
    *,
    terminal_status: str | None = None,
) -> list[int]:
    """在单个事务内追加事件；可同时提交终态状态（模拟真实终态事务）。"""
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
            run.completed_at = datetime.now(UTC)
        await session.commit()
    return sequences


def _service(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    batch_size: int = 200,
    poll: float = 0.05,
    heartbeat: float = 30.0,
    access_recheck: float = 0.05,
    max_connection: float = 30.0,
    db_error_retries: int = 2,
) -> SSEStreamService:
    return SSEStreamService(
        query=RunEventQueryService(session_factory),
        poll_interval_seconds=poll,
        heartbeat_interval_seconds=heartbeat,
        access_recheck_seconds=access_recheck,
        max_connection_seconds=max_connection,
        batch_size=batch_size,
        retry_milliseconds=0,
        db_error_retries=db_error_retries,
    )


def _principal(user_id: uuid.UUID, token_version: int = 0) -> SSEPrincipal:
    return SSEPrincipal(
        user_id=user_id,
        token_version=token_version,
        token_expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )


async def _collect(
    service: SSEStreamService,
    *,
    run_id: uuid.UUID,
    principal: SSEPrincipal,
    last_event_id: int = 0,
    max_wait: float = 5.0,
) -> list[Frame]:
    async def _run() -> list[Frame]:
        frames: list[Frame] = []
        async for chunk in service.stream(
            run_id=run_id, principal=principal, last_event_id=last_event_id
        ):
            frames.append(parse_frame(chunk))
        return frames

    return await asyncio.wait_for(_run(), timeout=max_wait)


async def test_sequence_allocation_serializes_commit_order(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """行锁保证低序号事务先提交：读者绝不会先看到高序号而永久跳过低序号。"""
    _, _, run_id, _ = await _seed_run(session_factory)
    first_appended = asyncio.Event()
    first_may_commit = asyncio.Event()
    second_attempting = asyncio.Event()

    async def writer_first() -> None:
        async with session_factory() as session:
            await TaskEventRepository(session).append_run_event(
                run_id=run_id,
                event_type="step_started",
                event_source="writer-a",
                event_data={"order": 1},
            )
            first_appended.set()
            await first_may_commit.wait()
            await session.commit()

    async def writer_second() -> None:
        await first_appended.wait()
        async with session_factory() as session:
            second_attempting.set()
            await TaskEventRepository(session).append_run_event(
                run_id=run_id,
                event_type="step_completed",
                event_source="writer-b",
                event_data={"order": 2},
            )
            await session.commit()

    first = asyncio.create_task(writer_first())
    await asyncio.wait_for(first_appended.wait(), 2)
    second = asyncio.create_task(writer_second())
    await asyncio.wait_for(second_attempting.wait(), 2)
    await asyncio.sleep(0.2)
    # 第二个写入者必须阻塞在 Run 行锁上，不能先提交序号 2。
    assert not second.done()
    async with session_factory() as session:
        visible = (
            (
                await session.execute(
                    select(TaskEvent.sequence_number)
                    .where(TaskEvent.run_id == run_id)
                    .order_by(TaskEvent.sequence_number.asc())
                )
            )
            .scalars()
            .all()
        )
    assert visible == []

    first_may_commit.set()
    await asyncio.wait_for(asyncio.gather(first, second), 5)
    async with session_factory() as session:
        sequences = (
            (
                await session.execute(
                    select(TaskEvent.sequence_number)
                    .where(TaskEvent.run_id == run_id)
                    .order_by(TaskEvent.sequence_number.asc())
                )
            )
            .scalars()
            .all()
        )
    assert list(sequences) == [1, 2]


async def test_public_projection_filters_internal_events_and_keeps_ids(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id, _ = await _seed_run(session_factory)
    sequences = await _append(
        session_factory,
        run_id,
        [
            ("run_started", {"task_id": str(run_id)}),
            ("budget_initialized", {"limits": {"max_steps": 50}}),
            ("plan_created", {"plan_version": 1, "step_count": 1}),
            ("llm_attempt_reserved", {"attempt_id": "a1", "purpose": "plan"}),
            ("run_completed", {"final_answer_preview": "完成", "token_usage": None}),
        ],
        terminal_status="completed",
    )
    query = RunEventQueryService(session_factory)
    batch = await query.fetch_batch(run_id=run_id, user_id=user_id, after_sequence=0, limit=10)
    assert batch.scanned_through == sequences[-1]
    assert [event.sequence_number for event in batch.events] == [
        sequences[0],
        sequences[2],
        sequences[4],
    ]
    assert [event.event_type.value for event in batch.events] == [
        "task_started",
        "plan_created",
        "task_completed",
    ]
    assert "budget_initialized" not in json.dumps([e.data for e in batch.events])


async def test_stream_replays_across_batches_in_stable_order(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id, _ = await _seed_run(session_factory)
    event_list: list[tuple[str, dict[str, object] | None]] = []
    for index in range(7):
        event_list.append(("plan_created", {"plan_version": index + 1, "step_count": 1}))
        if index % 2 == 0:
            event_list.append(("llm_attempt_reserved", {"attempt_id": str(index)}))
    event_list.append(
        ("run_failed", {"stage_outcome": "verification_failed", "failure_reason": "x"})
    )
    await _append(session_factory, run_id, event_list, terminal_status="failed")

    frames = await _collect(
        _service(session_factory, batch_size=2),
        run_id=run_id,
        principal=_principal(user_id),
    )
    business = [f for f in frames if f.event is not None]
    assert [f.event for f in business] == ["plan_created"] * 7 + ["task_failed"]
    # 公开事件序号跳过内部事件；顺序稳定且无重复。
    assert [f.sequence for f in business] == [1, 3, 4, 6, 7, 9, 10, 12]


async def test_last_event_id_resumes_strictly_after_cursor(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id, _ = await _seed_run(session_factory)
    sequences = await _append(
        session_factory,
        run_id,
        [
            ("run_started", {"task_id": str(uuid.uuid4())}),
            ("plan_created", {"plan_version": 1, "step_count": 1}),
            (
                "step_started",
                {"step_id": str(uuid.uuid4()), "logical_id": "s1", "attempt_count": 0},
            ),
            ("run_completed", {"final_answer_preview": "ok", "token_usage": None}),
        ],
        terminal_status="completed",
    )
    frames = await _collect(
        _service(session_factory),
        run_id=run_id,
        principal=_principal(user_id),
        last_event_id=sequences[1],
    )
    business = [f for f in frames if f.event is not None]
    assert [f.event for f in business] == ["step_started", "task_completed"]
    assert [f.sequence for f in business] == [sequences[2], sequences[3]]


async def test_history_then_realtime_handoff_has_no_loss_window(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """历史/实时之间通过同一持久化游标衔接，不依赖任何进程内通知。"""
    user_id, _, run_id, _ = await _seed_run(session_factory)
    first = await _append(
        session_factory,
        run_id,
        [("run_started", {"task_id": str(uuid.uuid4())})],
    )
    service = _service(session_factory, poll=0.02)
    stream = service.stream(run_id=run_id, principal=_principal(user_id), last_event_id=0)
    try:
        assert parse_frame(await asyncio.wait_for(stream.__anext__(), 2)).comment is None
        first_frame = parse_frame(await asyncio.wait_for(stream.__anext__(), 2))
        assert first_frame.sequence == first[0]
        assert first_frame.event == "task_started"

        # 客户端“在线”期间由另一事务写入内部事件、公开事件与终态事件。
        new_sequences = await _append(
            session_factory,
            run_id,
            [
                ("budget_initialized", {"x": 1}),
                ("plan_created", {"plan_version": 1, "step_count": 1}),
                ("run_completed", {"final_answer_preview": "最终", "token_usage": None}),
            ],
            terminal_status="completed",
        )
        plan = parse_frame(await asyncio.wait_for(stream.__anext__(), 2))
        done = parse_frame(await asyncio.wait_for(stream.__anext__(), 2))
        assert (plan.sequence, plan.event) == (new_sequences[1], "plan_created")
        assert (done.sequence, done.event) == (new_sequences[2], "task_completed")
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(stream.__anext__(), 2)
    finally:
        await stream.aclose()


async def test_status_snapshot_after_empty_poll_fetches_terminal_event(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """状态快照显示 last_event_sequence > 游标时，必须继续读取而不是关闭。"""
    user_id, _, run_id, _ = await _seed_run(session_factory)
    await _append(session_factory, run_id, [("run_started", {"task_id": str(uuid.uuid4())})])

    class _RaceQuery(RunEventQueryService):
        """在第一次空轮询之后、状态读取之前提交终态事务。"""

        def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
            super().__init__(factory)
            self.injected = False

        async def poll(self, **kwargs: object) -> PollResult:  # type: ignore[override]
            result = await super().poll(**kwargs)  # type: ignore[arg-type]
            if result.access is not None and not self.injected:
                self.injected = True
                await _append(
                    session_factory,
                    run_id,
                    [("run_completed", {"final_answer_preview": "终态", "token_usage": None})],
                    terminal_status="completed",
                )
                # 重新读取状态：终态事件已提交，last_event_sequence 超过游标。
                refreshed = await self.check_access(run_id=run_id, user_id=user_id)
                return PollResult(batch=result.batch, access=refreshed)
            return result

    service = SSEStreamService(
        query=_RaceQuery(session_factory),
        poll_interval_seconds=0.02,
        heartbeat_interval_seconds=30.0,
        access_recheck_seconds=0.02,
        max_connection_seconds=30.0,
        batch_size=10,
        retry_milliseconds=0,
        db_error_retries=2,
    )
    frames = await _collect(service, run_id=run_id, principal=_principal(user_id))
    business = [f for f in frames if f.event is not None]
    assert [f.event for f in business] == ["task_started", "task_completed"]


async def test_stream_releases_session_before_yielding(
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    user_id, _, run_id, _ = await _seed_run(session_factory)
    await _append(
        session_factory,
        run_id,
        [
            ("run_started", {"task_id": str(uuid.uuid4())}),
            ("run_completed", {"final_answer_preview": "ok", "token_usage": None}),
        ],
        terminal_status="completed",
    )
    service = _service(session_factory)
    stream = service.stream(run_id=run_id, principal=_principal(user_id), last_event_id=0)
    try:
        await stream.__anext__()  # retry 帧，尚未查询数据库
        frame = parse_frame(await stream.__anext__())
        assert frame.event == "task_started"
        # 在客户端消费事件的悬挂点，不得持有任何数据库连接/事务。
        assert engine.pool.checkedout() == 0
    finally:
        await stream.aclose()


async def test_revoked_token_version_closes_idle_stream(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id, _ = await _seed_run(session_factory)
    service = _service(session_factory, poll=0.02, access_recheck=0.05)
    stream = service.stream(run_id=run_id, principal=_principal(user_id, 0), last_event_id=0)
    try:
        await stream.__anext__()  # retry
        async with session_factory() as session:
            user = await UserRepository(session).get_by_id(user_id)
            assert user is not None
            user.token_version += 1
            await session.commit()

        async def _drain() -> None:
            async for _ in stream:
                pass

        await asyncio.wait_for(_drain(), timeout=3)
    finally:
        await stream.aclose()


async def test_shutdown_event_closes_stream_with_comment(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id, _ = await _seed_run(session_factory)
    shutdown = asyncio.Event()
    service = _service(session_factory, poll=0.02)
    stream = service.stream(
        run_id=run_id, principal=_principal(user_id), last_event_id=0, shutdown=shutdown
    )
    try:
        await stream.__anext__()  # retry
        shutdown.set()
        frame = parse_frame(await asyncio.wait_for(stream.__anext__(), 2))
        assert frame.comment == "server_shutdown"
        assert SERVER_SHUTDOWN_FRAME == ": server_shutdown\n\n"
        with pytest.raises(StopAsyncIteration):
            await stream.__anext__()
    finally:
        await stream.aclose()


async def test_heartbeat_is_sent_without_changing_cursor(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, _, run_id, _ = await _seed_run(session_factory)
    service = _service(session_factory, poll=0.02, heartbeat=0.05, access_recheck=10)
    stream = service.stream(run_id=run_id, principal=_principal(user_id), last_event_id=0)
    try:
        assert parse_frame(await stream.__anext__()).comment is None  # retry
        frame = parse_frame(await asyncio.wait_for(stream.__anext__(), 2))
        assert frame.comment == "heartbeat"
        assert HEARTBEAT_FRAME == ": heartbeat\n\n"
        assert frame.sequence is None and frame.event is None
    finally:
        await stream.aclose()


async def test_database_errors_are_bounded_and_safe() -> None:
    class _UnavailableQuery:
        async def poll(self, **kwargs: object) -> object:
            raise OperationalError("SELECT", {}, RuntimeError("db down"))

        async def check_access(self, **kwargs: object) -> object:
            raise OperationalError("SELECT", {}, RuntimeError("db down"))

    service = SSEStreamService(
        query=_UnavailableQuery(),  # type: ignore[arg-type]
        poll_interval_seconds=0.01,
        heartbeat_interval_seconds=1.0,
        access_recheck_seconds=0.01,
        max_connection_seconds=30.0,
        batch_size=10,
        retry_milliseconds=0,
        db_error_retries=1,
    )
    frames = await _collect(
        service, run_id=uuid.uuid4(), principal=_principal(uuid.uuid4()), max_wait=3
    )
    assert frames[0].comment is None
    last = frames[-1]
    assert last.event == "error"
    assert last.data is not None
    assert last.data["error_type"] == "stream_unavailable"
    assert "db down" not in json.dumps(last.data)


async def test_cross_user_run_is_not_visible(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _, _, run_id, _ = await _seed_run(session_factory)
    other_user, _, _, _ = await _seed_run(session_factory)
    query = RunEventQueryService(session_factory)
    with pytest.raises(NotFoundError):
        await query.get_access(run_id=run_id, user_id=other_user)
    assert await query.check_access(run_id=run_id, user_id=other_user) is None


async def test_terminal_payload_matches_persisted_message_and_creates_none(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id, task_id, run_id, _ = await _seed_run(session_factory)
    answer = "最终答案：1+1=2"
    async with session_factory() as session:
        conversation = Conversation(user_id=user_id, title="SSE 最终消息验收")
        session.add(conversation)
        await session.flush()
        task = await session.get(Task, task_id)
        assert task is not None
        task.conversation_id = conversation.id
        message = Message(
            user_id=user_id,
            conversation_id=conversation.id,
            role="assistant",
            content=answer,
            content_type="markdown",
            task_id=task_id,
        )
        session.add(message)
        await session.flush()
        await TaskEventRepository(session).append_run_event(
            run_id=run_id,
            event_type="run_completed",
            event_source="runtime",
            event_data={"final_answer_preview": answer, "token_usage": None},
            allow_terminal=True,
        )
        run = await session.get(ExecutionRun, run_id)
        assert run is not None
        run.status = "completed"
        await session.commit()
        message_id = message.id

    first = await _collect(_service(session_factory), run_id=run_id, principal=_principal(user_id))
    terminal = next(f for f in first if f.event == "task_completed")
    assert terminal.data is not None
    assert terminal.data["final_answer"] == answer

    async with session_factory() as session:
        rows = (
            (await session.execute(select(Message).where(Message.task_id == task_id)))
            .scalars()
            .all()
        )
        assert [row.id for row in rows] == [message_id]
        assert rows[0].content == terminal.data["final_answer"]

    # 再次重放（模拟断线重连）不会创建任何新消息或新业务事件。
    await _collect(_service(session_factory), run_id=run_id, principal=_principal(user_id))
    async with session_factory() as session:
        count = len(
            (await session.execute(select(Message).where(Message.task_id == task_id)))
            .scalars()
            .all()
        )
        assert count == 1


_ASGI_SCOPE: dict[str, Any] = {
    "type": "http",
    "method": "GET",
    "path": "/",
    "headers": [],
    "asgi": {"version": "3.0", "spec_version": "2.3"},
}


class _BlockingSend:
    """确定性 ASGI send：第 N 个 body 之后永久阻塞。"""

    def __init__(self, *, block_after_bodies: int) -> None:
        self.messages: list[dict[str, Any]] = []
        self.delivered: list[dict[str, Any]] = []
        self.blocked = asyncio.Event()
        self._release = asyncio.Event()
        self._after = block_after_bodies
        self.body_count = 0

    async def __call__(self, message: dict[str, Any]) -> None:
        self.messages.append(message)
        if message["type"] == "http.response.body":
            self.body_count += 1
            if self.body_count > self._after:
                self.blocked.set()
                await self._release.wait()
        self.delivered.append(message)


async def _never_disconnect() -> dict[str, Any]:
    await asyncio.Event().wait()
    return {}


async def test_corrupt_public_event_emits_safe_error_and_continues(
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "FICTIONAL_SECRET_MARKER_04B"
    user_id, _, run_id, _ = await _seed_run(session_factory)
    await _append(
        session_factory,
        run_id,
        [
            ("run_started", {"task_id": str(uuid.uuid4())}),
            ("step_started", {"step_id": "not-a-uuid", "secret_marker": secret}),
            ("plan_created", {"plan_version": 1, "step_count": 1}),
            ("run_completed", {"final_answer_preview": "完成", "token_usage": None}),
        ],
        terminal_status="completed",
    )
    with caplog.at_level(logging.WARNING, logger="app.services.sse"):
        frames = await _collect(
            _service(session_factory), run_id=run_id, principal=_principal(user_id)
        )
    assert [frame.event for frame in frames if frame.event] == [
        "task_started",
        "error",
        "plan_created",
        "task_completed",
    ]
    error = next(frame for frame in frames if frame.event == "error")
    assert error.sequence is None
    assert error.data is not None
    assert error.data["error_type"] == "event_projection_failed"
    serialized = json.dumps([frame.data for frame in frames], ensure_ascii=False)
    assert secret not in serialized
    assert secret not in caplog.text

    # 重连从最后成功公开事件之后，仍能拿到后续合法事件（损坏事件不被静默吞掉）。
    first_id = next(frame.sequence for frame in frames if frame.event == "task_started")
    assert first_id is not None
    replay = await _collect(
        _service(session_factory),
        run_id=run_id,
        principal=_principal(user_id),
        last_event_id=first_id,
    )
    replay_events = [frame.event for frame in replay if frame.event]
    assert "error" in replay_events
    assert "plan_created" in replay_events
    assert replay_events[-1] == "task_completed"


async def test_corrupt_terminal_event_closes_without_fake_success(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.event_query as event_query_module

    user_id, _, run_id, _ = await _seed_run(session_factory)
    await _append(
        session_factory,
        run_id,
        [
            ("run_started", {"task_id": str(uuid.uuid4())}),
            ("run_completed", {"final_answer_preview": "完成", "token_usage": None}),
        ],
        terminal_status="completed",
    )
    original = event_query_module.project_event

    def _fail_terminal(row: Any, enrichment: Any) -> Any:
        if row.event_type == "run_completed":
            return None
        return original(row, enrichment)

    monkeypatch.setattr(event_query_module, "project_event", _fail_terminal)
    frames = await _collect(_service(session_factory), run_id=run_id, principal=_principal(user_id))
    assert [frame.event for frame in frames if frame.event] == ["task_started", "error"]
    assert all(frame.event != "task_completed" for frame in frames)
    terminal_notice = frames[-1]
    assert terminal_notice.data is not None
    assert terminal_notice.data["error_type"] == "event_projection_failed"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"final_answer_preview": None},
        {"final_answer_preview": ""},
        {"final_answer_preview": "   "},
        {"final_answer_preview": 42},
    ],
    ids=["missing", "null", "empty", "whitespace", "wrong-type"],
)
async def test_completed_event_without_valid_preview_never_fabricates_success(
    session_factory: async_sessionmaker[AsyncSession],
    payload: dict[str, object],
) -> None:
    """真实 run_completed 载荷损坏：只允许安全 error + 受控关闭。"""
    user_id, _, run_id, _ = await _seed_run(session_factory)
    await _append(
        session_factory,
        run_id,
        [
            ("run_started", {"task_id": str(uuid.uuid4())}),
            ("run_completed", payload),
        ],
        terminal_status="completed",
    )
    frames = await _collect(_service(session_factory), run_id=run_id, principal=_principal(user_id))
    events = [frame.event for frame in frames if frame.event]
    assert events == ["task_started", "error"], events
    terminal_notice = frames[-1]
    assert terminal_notice.sequence is None
    assert terminal_notice.data is not None
    assert terminal_notice.data["error_type"] == "event_projection_failed"
    assert all(frame.event != "task_completed" for frame in frames)


async def test_send_timeout_releases_session_and_reconnect_replays(
    session_factory: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    user_id, _, run_id, _ = await _seed_run(session_factory)
    await _append(
        session_factory,
        run_id,
        [
            ("run_started", {"task_id": str(uuid.uuid4())}),
            ("plan_created", {"plan_version": 1, "step_count": 1}),
            ("run_completed", {"final_answer_preview": "完成", "token_usage": None}),
        ],
        terminal_status="completed",
    )
    principal = _principal(user_id)
    manager = SSEConnectionManager(max_connections_per_user=5, max_global_connections=1000)
    assert manager.acquire(user_id) is AcquireResult.OK
    lease = manager.lease(user_id)
    body = _service(session_factory).stream(run_id=run_id, principal=principal, last_event_id=0)
    send = _BlockingSend(block_after_bodies=2)
    response = SSEResponse(
        body,
        lease=lease,
        deadline=asyncio.get_running_loop().time() + 30,
        shutdown_event=None,
        send_timeout_seconds=0.15,
        media_type="text/event-stream",
    )
    task = asyncio.create_task(response(_ASGI_SCOPE, _never_disconnect, send))
    await asyncio.wait_for(send.blocked.wait(), 2)
    # 发送阻塞时生成器悬挂在 yield；数据库 Session 已释放。
    assert engine.pool.checkedout() == 0
    await asyncio.wait_for(task, 2)
    assert manager.active_connections == 0

    sent_text = b"".join(
        message["body"]
        for message in send.delivered
        if message["type"] == "http.response.body" and message.get("body")
    ).decode("utf-8")
    sent_ids = [int(line[4:]) for line in sent_text.splitlines() if line.startswith("id: ")]
    assert sent_ids == [1]
    replay = await _collect(
        _service(session_factory),
        run_id=run_id,
        principal=principal,
        last_event_id=sent_ids[-1],
    )
    assert [frame.event for frame in replay if frame.event] == [
        "plan_created",
        "task_completed",
    ]
