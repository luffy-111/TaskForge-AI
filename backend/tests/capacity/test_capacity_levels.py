"""Batch E-2 L1/L2/L3 sequential capacity levels.

Each level uses its own run id and its own temporary PostgreSQL database. The
levels run strictly in order; a failed level stops the sequence. No Dispatcher
or Recovery consumer is started, so created Pending tasks are not executed.
"""

from __future__ import annotations

from dataclasses import dataclass

from tests.capacity.support.db import (
    CapacityRun,
    postgres_server_version,
    provision_capacity_database,
)
from tests.capacity.support.http import (
    CapacityTaskClient,
    ConcurrencyProbe,
    capacity_http_app,
    db_counts,
    environment_payload,
    pool_snapshot,
    provision_capacity_users,
    sample_pool,
    summarize_pool,
    write_evidence,
)
from tests.capacity.support.loadgen import (
    RunSummary,
    build_load_plan,
    new_capacity_run_id,
    percentile,
    run_load,
)


@dataclass(frozen=True, slots=True)
class LevelConfig:
    name: str
    user_count: int
    global_concurrency: int
    per_user_concurrency: int
    total_requests: int
    duration_seconds: float
    seed: int


LEVELS = (
    LevelConfig(
        name="L1",
        user_count=10,
        global_concurrency=20,
        per_user_concurrency=2,
        total_requests=200,
        duration_seconds=120.0,
        seed=2026120601,
    ),
    LevelConfig(
        name="L2",
        user_count=50,
        global_concurrency=50,
        per_user_concurrency=1,
        total_requests=500,
        duration_seconds=300.0,
        seed=2026120602,
    ),
    LevelConfig(
        name="L3",
        user_count=100,
        global_concurrency=100,
        per_user_concurrency=1,
        total_requests=1000,
        duration_seconds=300.0,
        seed=2026120603,
    ),
)


def _latency_by_business_code(summary: RunSummary) -> dict[str, dict[str, float | int]]:
    grouped: dict[str, list[float]] = {}
    for result in summary.results:
        code = "none" if result.business_code is None else str(result.business_code)
        grouped.setdefault(code, []).append(result.elapsed_ms)
    payload: dict[str, dict[str, float | int]] = {}
    for code, values in sorted(grouped.items()):
        ordered = sorted(values)
        payload[code] = {
            "count": len(ordered),
            "p50": percentile(ordered, 50.0) or 0.0,
            "p95": percentile(ordered, 95.0) or 0.0,
            "max": ordered[-1],
        }
    return payload


async def _run_level(
    run: CapacityRun,
    config: LevelConfig,
) -> tuple[RunSummary, dict[str, object]]:
    async with capacity_http_app(run) as (app, client, settings):
        users = await provision_capacity_users(
            run,
            count=config.user_count,
            settings=settings,
        )
        plan = build_load_plan(
            run_id=run.run_id,
            user_count=config.user_count,
            total_requests=config.total_requests,
            seed=config.seed,
            per_user_concurrency=config.per_user_concurrency,
        )
        probe = ConcurrencyProbe()
        async with sample_pool(app.state.db.engine) as pool_samples:
            summary = await run_load(
                plan,
                CapacityTaskClient(client, users, probe),
                global_concurrency=config.global_concurrency,
                request_timeout_seconds=30.0,
                duration_seconds=config.duration_seconds,
                postgres_version=run.postgres_version,
            )
        counts = await db_counts(run, user_ids=[user.user_id for user in users])
        pool = summarize_pool(pool_samples)

        assert summary.stats.skipped == 0, f"{config.name} skipped requests"
        assert summary.stats.timeout == 0, f"{config.name} had request timeouts"
        assert summary.stats.exception == 0, f"{config.name} had client exceptions"
        assert summary.stats.other_5xx == 0, f"{config.name} had unclassified 5xx"
        assert summary.stats.code_50301 == 0, (
            f"{config.name} had {summary.stats.code_50301} 50301 lock waits; analyze "
            "the 2s lock timeout and 8s admission budget before continuing"
        )
        assert (
            summary.stats.success == 100
        ), f"{config.name} success={summary.stats.success}, expected the global cap of 100"
        assert counts["pending_tasks"] == summary.stats.success
        assert counts["tasks"] == summary.stats.success
        assert counts["runs"] == summary.stats.success
        assert counts["user_messages"] == summary.stats.success
        assert counts["completed_tasks"] == 0

        if config.name in {"L2", "L3"}:
            assert (
                summary.stats.code_42903 == 0
            ), f"{config.name} had {summary.stats.code_42903} user-level rejections"
            assert summary.stats.code_42904 == config.total_requests - 100

        payload = summary.as_dict()
        payload["level"] = config.name
        payload["level_config"] = {
            "user_count": config.user_count,
            "global_concurrency": config.global_concurrency,
            "per_user_concurrency": config.per_user_concurrency,
            "total_requests": config.total_requests,
            "duration_seconds": config.duration_seconds,
            "seed": config.seed,
        }
        payload["database_counts"] = counts
        payload["pool"] = pool
        payload["pool_final"] = pool_snapshot(app.state.db.engine)
        payload["concurrency"] = probe.snapshot()
        payload["latency_by_business_code"] = _latency_by_business_code(summary)
        write_evidence(
            run,
            summary=summary,
            payload=payload,
            db_counts_payload=counts,
            environment=environment_payload(run, settings, load=summary.load),
        )
        return summary, counts


async def test_l1_l2_l3_sequential(pg_uri: str) -> None:
    for config in LEVELS:
        run_id = new_capacity_run_id()
        async with provision_capacity_database(pg_uri) as database:
            run = CapacityRun(
                run_id=run_id,
                user_prefix=f"capacity-{run_id}",
                database=database,
                postgres_version=await postgres_server_version(database),
            )
            summary, _counts = await _run_level(run, config)
            # Surface the actual distribution for the implementation report.
            print(
                f"{config.name} {summary.stats.as_dict()} "
                f"throughput={summary.throughput:.3f} "
                f"p50={summary.percentiles.p50} p95={summary.percentiles.p95} "
                f"p99={summary.percentiles.p99} max={summary.percentiles.maximum}"
            )
