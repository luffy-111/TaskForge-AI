"""Unit tests for the 03-B E-1 capacity test infrastructure.

These tests validate the load generator, statistics, evidence serialisation and
the isolated PostgreSQL provisioning helper. They do not execute L1/L2/L3
capacity runs and do not exercise E-2 admission correctness.
"""

from __future__ import annotations

import asyncio
import csv
import json
import uuid
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import asyncpg
import pytest
from sqlalchemy import make_url, text

from app.core.database import Database
from app.repositories.user import UserRepository
from tests.capacity.support.db import (
    assert_loopback_database_url,
    cleanup_capacity_users,
    provision_capacity_database,
)
from tests.capacity.support.loadgen import (
    LoadRequest,
    Percentiles,
    RequestOutcome,
    RequestResult,
    build_load_plan,
    build_stats,
    new_capacity_run_id,
    percentile,
    run_load,
    write_results_csv,
)


def _result(
    index: int,
    *,
    status_code: int | None = 201,
    business_code: int | None = None,
    success: bool = True,
    elapsed_ms: float = 10.0,
    timed_out: bool = False,
    exception_type: str | None = None,
) -> RequestResult:
    return RequestResult(
        index=index,
        user_key=f"u{index:04d}",
        request_type="create",
        status_code=status_code,
        business_code=business_code,
        elapsed_ms=elapsed_ms,
        success=success,
        timed_out=timed_out,
        exception_type=exception_type,
    )


def test_new_capacity_run_id_is_unique() -> None:
    first = new_capacity_run_id()
    second = new_capacity_run_id()
    assert first.startswith("cap-")
    assert second.startswith("cap-")
    assert first != second


def test_empty_results_have_no_percentiles() -> None:
    stats = build_stats([], total_requests=0)
    assert stats.total == 0
    assert stats.completed == 0
    assert stats.skipped == 0
    assert stats.success == 0
    assert stats.rejected == 0
    percentiles = Percentiles.from_values([])
    assert percentiles.as_dict() == {"p50": None, "p95": None, "p99": None, "max": None}


def test_single_request_percentiles() -> None:
    percentiles = Percentiles.from_values([42.0])
    assert percentiles.p50 == 42.0
    assert percentiles.p95 == 42.0
    assert percentiles.p99 == 42.0
    assert percentiles.maximum == 42.0


def test_percentile_nearest_rank_boundaries() -> None:
    values = [10.0, 20.0, 30.0, 40.0]
    assert percentile(values, 50.0) == 20.0
    assert percentile(values, 95.0) == 40.0
    assert percentile(values, 99.0) == 40.0

    hundred = [float(value) for value in range(1, 101)]
    assert percentile(hundred, 50.0) == 50.0
    assert percentile(hundred, 95.0) == 95.0
    assert percentile(hundred, 99.0) == 99.0
    assert Percentiles.from_values(hundred).maximum == 100.0

    assert percentile([], 50.0) is None
    with pytest.raises(ValueError):
        percentile([], 0.0)
    with pytest.raises(ValueError):
        percentile([1.0], 0.0)
    with pytest.raises(ValueError):
        percentile([1.0], 101.0)


def test_success_and_capacity_rejections_are_classified_separately() -> None:
    results = [
        _result(0, status_code=201, business_code=None, success=True),
        _result(1, status_code=201, business_code=0, success=True),
        _result(2, status_code=429, business_code=42902, success=False),
        _result(3, status_code=429, business_code=42903, success=False),
        _result(4, status_code=429, business_code=42904, success=False),
        _result(5, status_code=503, business_code=50301, success=False),
    ]
    stats = build_stats(results)
    assert stats.total == 6
    assert stats.completed == 6
    assert stats.success == 2
    assert stats.code_42902 == 1
    assert stats.code_42903 == 1
    assert stats.code_42904 == 1
    assert stats.rejected == 3
    assert stats.code_50301 == 1
    assert stats.other_5xx == 0


def test_unclassified_5xx_timeout_and_exception_are_separate() -> None:
    results = [
        _result(0, status_code=500, business_code=None, success=False),
        _result(1, status_code=None, success=False, timed_out=True),
        _result(2, status_code=None, success=False, exception_type="ValueError"),
        _result(3, status_code=403, success=False),
    ]
    stats = build_stats(results)
    assert stats.other_5xx == 1
    assert stats.timeout == 1
    assert stats.exception == 1
    assert stats.other == 1
    assert stats.rejected == 0
    assert stats.code_50301 == 0


def test_skipped_plan_items_are_accounted_for() -> None:
    results = [_result(0), None, None]
    stats = build_stats(results, total_requests=3)
    assert stats.total == 3
    assert stats.completed == 1
    assert stats.skipped == 2


def test_build_load_plan_is_seed_deterministic_and_balanced() -> None:
    first = build_load_plan(
        run_id="cap-test",
        user_count=4,
        total_requests=20,
        seed=7,
    )
    second = build_load_plan(
        run_id="cap-test",
        user_count=4,
        total_requests=20,
        seed=7,
    )
    third = build_load_plan(
        run_id="cap-test",
        user_count=4,
        total_requests=20,
        seed=8,
    )
    assert first.requests == second.requests
    assert first.requests != third.requests
    assert Counter(request.user_index for request in first.requests) == {
        0: 5,
        1: 5,
        2: 5,
        3: 5,
    }
    assert first.total_requests == 20


def test_build_load_plan_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        build_load_plan(run_id="", user_count=1, total_requests=1, seed=1)
    with pytest.raises(ValueError):
        build_load_plan(run_id="cap", user_count=0, total_requests=1, seed=1)
    with pytest.raises(ValueError):
        build_load_plan(run_id="cap", user_count=1, total_requests=0, seed=1)
    with pytest.raises(ValueError):
        build_load_plan(
            run_id="cap",
            user_count=1,
            total_requests=1,
            seed=1,
            per_user_concurrency=0,
        )


async def test_run_load_is_deterministic_for_same_plan_and_fake() -> None:
    plan = build_load_plan(
        run_id="cap-smoke",
        user_count=2,
        total_requests=20,
        seed=11,
        per_user_concurrency=2,
    )

    async def fake(request: LoadRequest) -> RequestOutcome:
        await asyncio.sleep(0)
        if request.index % 3 == 0:
            return RequestOutcome(status_code=429, business_code=42904)
        return RequestOutcome(status_code=201, business_code=0)

    first = await run_load(plan, fake, global_concurrency=4)
    second = await run_load(plan, fake, global_concurrency=4)
    assert first.stats == second.stats
    assert first.stats.completed == 20
    assert first.stats.success == 13
    assert first.stats.code_42904 == 7
    assert first.error_code_distribution == second.error_code_distribution


async def test_run_load_records_timeout_without_escaping_worker() -> None:
    plan = build_load_plan(
        run_id="cap-timeout",
        user_count=1,
        total_requests=1,
        seed=1,
    )

    async def slow(request: LoadRequest) -> RequestOutcome:
        await asyncio.sleep(0.05)
        return RequestOutcome(status_code=201)

    summary = await run_load(plan, slow, request_timeout_seconds=0.005)
    assert summary.stats.completed == 1
    assert summary.stats.timeout == 1
    assert summary.stats.success == 0


async def test_run_load_isolates_request_exceptions() -> None:
    plan = build_load_plan(
        run_id="cap-exception",
        user_count=1,
        total_requests=2,
        seed=1,
    )

    async def flaky(request: LoadRequest) -> RequestOutcome:
        if request.index == 0:
            raise RuntimeError("must not be recorded verbatim")
        return RequestOutcome(status_code=201)

    summary = await run_load(plan, flaky, global_concurrency=1)
    assert summary.stats.success == 1
    assert summary.stats.exception == 1
    assert summary.stats.completed == 2


async def test_run_load_cancellation_reaps_all_workers() -> None:
    plan = build_load_plan(
        run_id="cap-cancel",
        user_count=2,
        total_requests=8,
        seed=1,
    )

    async def forever(request: LoadRequest) -> RequestOutcome:
        await asyncio.Event().wait()
        return RequestOutcome(status_code=201)

    task = asyncio.create_task(run_load(plan, forever, global_concurrency=2))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    workers = [
        pending
        for pending in asyncio.all_tasks()
        if pending.get_name().startswith("capacity-worker-")
    ]
    assert workers == []


async def test_json_and_csv_evidence_are_parseable_and_non_sensitive(
    tmp_path: Path,
) -> None:
    plan = build_load_plan(
        run_id="cap-evidence",
        user_count=1,
        total_requests=3,
        seed=3,
    )

    async def fake(request: LoadRequest) -> RequestOutcome:
        if request.index == 2:
            return RequestOutcome(status_code=429, business_code=42903)
        return RequestOutcome(status_code=201)

    summary = await run_load(
        plan,
        fake,
        global_concurrency=1,
        postgres_version="16.2-test",
    )
    json_path = tmp_path / "summary.json"
    summary.write_json(json_path)
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["capacity_run_id"] == "cap-evidence"
    assert payload["seed"] == 3
    assert payload["postgres_version"] == "16.2-test"
    assert payload["stats"]["completed"] == 3
    assert payload["stats"]["42903"] == 1
    assert payload["percentiles"]["max"] is not None
    assert "Authorization" not in json.dumps(payload)
    assert "password" not in json.dumps(payload).lower()

    results = [
        _result(0, status_code=201),
        _result(1, status_code=429, business_code=42903, success=False),
    ]
    csv_path = tmp_path / "results.csv"
    write_results_csv(csv_path, results)
    with csv_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert rows[0]["status_code"] == "201"
    assert rows[1]["business_code"] == "42903"
    assert "exception_type" in rows[0]

    summary_csv = tmp_path / "summary.csv"
    summary.write_csv(summary_csv)
    with summary_csv.open(encoding="utf-8", newline="") as handle:
        summary_rows = list(csv.DictReader(handle))
    assert len(summary.results) == 3
    assert len(summary_rows) == 3


def test_loopback_database_guard_rejects_remote_hosts() -> None:
    assert_loopback_database_url("postgresql+asyncpg://user:pass@127.0.0.1:5433/db")
    assert_loopback_database_url("postgresql+asyncpg://user:pass@localhost:5433/db")
    with pytest.raises(ValueError):
        assert_loopback_database_url("postgresql+asyncpg://user:pass@db.example.com:5432/db")
    with pytest.raises(ValueError):
        assert_loopback_database_url("postgresql+asyncpg://user:pass@10.0.0.5:5432/db")


@pytest.mark.parametrize(
    "query",
    [
        "?host=db.example.com",
        "?hostaddr=10.0.0.5",
        "?port=5432",
        "?dbname=other",
        "?user=other",
        "?service=other",
        "?options=-csearch_path%3Dx",
        "?host=127.0.0.1&host=db.example.com",
        "?%68ost=db.example.com",
    ],
)
def test_loopback_database_guard_rejects_query_overrides(query: str) -> None:
    with pytest.raises(ValueError):
        assert_loopback_database_url(f"postgresql+asyncpg://user:pass@127.0.0.1:5433/db{query}")


def test_loopback_database_guard_allows_pgserver_socket_query_on_posix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tests.capacity.support.db._IS_WINDOWS", False)
    socket_host = quote(tmp_path.as_posix(), safe="")
    assert_loopback_database_url(
        f"postgresql+asyncpg://postgres:@/db?host={socket_host}",
    )


@pytest.mark.parametrize(
    "query",
    [
        "?host=db.example.com",
        "?host=127.0.0.1",
        "?host=/definitely/not/a/socket/directory",
        f"?host={quote('/tmp/pg_sock', safe='')}&port=5432",
        f"?host={quote('/tmp/pg_sock', safe='')}&host={quote('/tmp/other', safe='')}",
    ],
)
def test_loopback_database_guard_rejects_unsafe_posix_query(
    query: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tests.capacity.support.db._IS_WINDOWS", False)
    with pytest.raises(ValueError):
        assert_loopback_database_url(f"postgresql+asyncpg://postgres:@/db{query}")


def test_loopback_database_guard_rejects_comma_socket_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tests.capacity.support.db._IS_WINDOWS", False)
    comma_dir = tmp_path / "sock,db.example.com"
    comma_dir.mkdir()
    socket_host = quote(comma_dir.as_posix(), safe="")
    with pytest.raises(ValueError):
        assert_loopback_database_url(
            f"postgresql+asyncpg://postgres:@/db?host={socket_host}",
        )


def test_loopback_database_guard_rejects_authority_plus_socket(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tests.capacity.support.db._IS_WINDOWS", False)
    socket_host = quote(tmp_path.as_posix(), safe="")
    with pytest.raises(ValueError):
        assert_loopback_database_url(
            f"postgresql+asyncpg://postgres@127.0.0.1/db?host={socket_host}",
        )


def test_loopback_database_guard_rejects_socket_query_when_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tests.capacity.support.db._IS_WINDOWS", True)
    socket_host = quote(tmp_path.as_posix(), safe="")
    with pytest.raises(ValueError):
        assert_loopback_database_url(
            f"postgresql+asyncpg://postgres:@/db?host={socket_host}",
        )


async def test_run_load_duration_seconds_marks_unstarted_requests_skipped() -> None:
    plan = build_load_plan(
        run_id="cap-duration",
        user_count=1,
        total_requests=10,
        seed=1,
    )

    async def slow(request: LoadRequest) -> RequestOutcome:
        await asyncio.sleep(0.05)
        return RequestOutcome(status_code=201)

    summary = await run_load(
        plan,
        slow,
        global_concurrency=1,
        request_timeout_seconds=1.0,
        duration_seconds=0.01,
    )
    assert summary.stats.total == 10
    assert summary.stats.completed == 1
    assert summary.stats.skipped == 9
    assert summary.stats.success == 1


async def test_capacity_database_is_isolated_and_disposed(pg_uri: str) -> None:
    async with provision_capacity_database(pg_uri) as database:
        url = database.engine.url
        socket_host = url.query.get("host")
        assert (url.host or "").lower() in {
            "127.0.0.1",
            "localhost",
            "::1",
        } or (isinstance(socket_host, str) and Path(socket_host).is_absolute())
        assert url.database is not None
        assert url.database.startswith("tf_cap_")
        assert database.engine.pool.size() == 20
        assert database.engine.pool._max_overflow == 10  # noqa: SLF001 - test assertion
        async with database.engine.connect() as connection:
            isolation = (await connection.execute(text("SHOW transaction_isolation"))).scalar_one()
            statement_timeout = (
                await connection.execute(text("SHOW statement_timeout"))
            ).scalar_one()
            lock_timeout = (await connection.execute(text("SHOW lock_timeout"))).scalar_one()
            version = (await connection.execute(text("SHOW server_version"))).scalar_one()
            for table_name in (
                "alembic_version",
                "tasks",
                "execution_runs",
                "users",
                "checkpoints",
                "checkpoint_blobs",
                "checkpoint_writes",
            ):
                relation = (
                    await connection.execute(
                        text("SELECT to_regclass(:relation)"),
                        {"relation": f"public.{table_name}"},
                    )
                ).scalar_one()
                assert relation is not None, f"missing table {table_name}"
        assert isolation == "read committed"
        assert statement_timeout == "5s"
        assert lock_timeout == "2s"
        assert version
        capacity_url = url.render_as_string(hide_password=False)

    # The dedicated database must be gone after the context manager exits.
    admin_dsn = (
        make_url(capacity_url).set(drivername="postgresql").render_as_string(hide_password=False)
    )
    with pytest.raises((asyncpg.PostgresError, OSError)):
        await asyncpg.connect(admin_dsn, timeout=2.0)


async def _database_exists(pg_uri: str, database_name: str) -> bool:
    admin_dsn = make_url(pg_uri).set(drivername="postgresql").render_as_string(hide_password=False)
    admin = await asyncpg.connect(admin_dsn)
    try:
        value = await admin.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1",
            database_name,
        )
    finally:
        await admin.close()
    return bool(value)


async def test_capacity_cleanup_is_prefix_scoped_and_like_safe(pg_uri: str) -> None:
    async with provision_capacity_database(pg_uri) as database:
        prefix = "capacity-run_%"
        async with database.session_factory() as session:
            await UserRepository(session).create(
                email=f"{prefix}-u0000@example.com",
                password_hash="not-used",
                nickname=None,
            )
            await UserRepository(session).create(
                email="capacity-runX%-u0000@example.com",
                password_hash="not-used",
                nickname=None,
            )
            await session.commit()

        deleted = await cleanup_capacity_users(database, prefix)
        assert deleted == 1
        async with database.session_factory() as session:
            emails = (
                (await session.execute(text("SELECT email FROM users ORDER BY email")))
                .scalars()
                .all()
            )
        assert emails == ["capacity-runX%-u0000@example.com"]


async def test_capacity_database_drops_when_dispose_fails(pg_uri: str) -> None:
    database_name: str | None = None
    with patch.object(
        Database,
        "dispose",
        new=AsyncMock(side_effect=RuntimeError("dispose failed")),
    ):
        with pytest.raises(RuntimeError, match="capacity database cleanup failed"):
            async with provision_capacity_database(pg_uri) as database:
                database_name = database.engine.url.database

    assert database_name is not None
    assert database_name.startswith("tf_cap_")
    assert not await _database_exists(pg_uri, database_name)


async def test_capacity_database_preserves_body_error_and_drops(pg_uri: str) -> None:
    database_name: str | None = None
    with pytest.raises(RuntimeError, match="body failed"):
        async with provision_capacity_database(pg_uri) as database:
            database_name = database.engine.url.database
            raise RuntimeError("body failed")

    assert database_name is not None
    assert not await _database_exists(pg_uri, database_name)


async def test_capacity_database_rethrows_cleanup_cancellation_after_dropping(
    pg_uri: str,
) -> None:
    database_name: str | None = None
    with patch.object(
        Database,
        "dispose",
        new=AsyncMock(side_effect=asyncio.CancelledError()),
    ):
        with pytest.raises(asyncio.CancelledError):
            async with provision_capacity_database(pg_uri) as database:
                database_name = database.engine.url.database

    assert database_name is not None
    assert not await _database_exists(pg_uri, database_name)


async def test_capacity_database_body_error_wins_over_cleanup_error(pg_uri: str) -> None:
    database_name: str | None = None
    with patch.object(
        Database,
        "dispose",
        new=AsyncMock(side_effect=RuntimeError("dispose failed")),
    ):
        with pytest.raises(RuntimeError, match="body failed"):
            async with provision_capacity_database(pg_uri) as database:
                database_name = database.engine.url.database
                raise RuntimeError("body failed")

    assert database_name is not None
    assert not await _database_exists(pg_uri, database_name)


@pytest.mark.parametrize("target", ["_run_alembic", "_run_checkpoint_setup"])
async def test_capacity_database_drops_after_initialization_failure(
    pg_uri: str,
    target: str,
) -> None:
    token = uuid.uuid4().hex[:12]

    class FakeUuid:
        hex = token

    with patch("tests.capacity.support.db.uuid.uuid4", return_value=FakeUuid()):
        with patch(f"tests.capacity.support.db.{target}", side_effect=RuntimeError("init failed")):
            with pytest.raises(RuntimeError, match="init failed"):
                async with provision_capacity_database(pg_uri):
                    pass

    assert not await _database_exists(pg_uri, f"tf_cap_{token}")
