"""Deterministic asynchronous load generation and capacity statistics (03-B E-1).

This module is test infrastructure only. It must never be imported by the
production application. It does not own HTTP clients or database sessions;
callers pass a request callable so the same generator can drive ASGI transports,
loopback HTTP, or controlled fakes without leaking credentials.

The generator is intentionally bounded:

* the plan is materialised before execution, so the request count is fixed;
* at most ``global_concurrency`` worker tasks are created;
* every user is guarded by its own semaphore;
* request exceptions are recorded per request and never escape the worker;
* cancellation cancels and awaits every worker before propagating.
"""

from __future__ import annotations

import asyncio
import csv
import json
import math
import platform
import random
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

CAPACITY_REJECTION_CODES = frozenset({42902, 42903, 42904})
LOCK_TIMEOUT_CODE = 50301
SUCCESS_BUSINESS_CODES = frozenset({0})

CSV_FIELDS = (
    "index",
    "user_key",
    "request_type",
    "status_code",
    "business_code",
    "elapsed_ms",
    "success",
    "timed_out",
    "exception_type",
)


def new_capacity_run_id() -> str:
    """Return a process-unique identifier safe to use in evidence and emails."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    return f"cap-{stamp}-{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True, slots=True)
class LoadRequest:
    """One planned request. ``user_key`` is an internal test identifier only."""

    index: int
    user_index: int
    user_key: str
    request_type: str


@dataclass(frozen=True, slots=True)
class LoadPlan:
    """A deterministic, fully materialised request plan."""

    run_id: str
    seed: int
    user_count: int
    per_user_concurrency: int
    request_type: str
    requests: tuple[LoadRequest, ...]

    @property
    def total_requests(self) -> int:
        return len(self.requests)


@dataclass(frozen=True, slots=True)
class RequestOutcome:
    """The minimal, non-sensitive result a request callable returns."""

    status_code: int
    business_code: int | None = None


@dataclass(frozen=True, slots=True)
class RequestResult:
    """One completed request record. Never contains bodies, headers or tokens."""

    index: int
    user_key: str
    request_type: str
    status_code: int | None
    business_code: int | None
    elapsed_ms: float
    success: bool
    timed_out: bool
    exception_type: str | None


@dataclass(frozen=True, slots=True)
class RunStats:
    """Aggregate request classification for one capacity run."""

    total: int
    completed: int
    skipped: int
    success: int
    rejected: int
    code_42902: int
    code_42903: int
    code_42904: int
    code_50301: int
    other_5xx: int
    timeout: int
    exception: int
    other: int

    def as_dict(self) -> dict[str, int]:
        return {
            "total": self.total,
            "completed": self.completed,
            "skipped": self.skipped,
            "success": self.success,
            "rejected": self.rejected,
            "42902": self.code_42902,
            "42903": self.code_42903,
            "42904": self.code_42904,
            "50301": self.code_50301,
            "other_5xx": self.other_5xx,
            "timeout": self.timeout,
            "exception": self.exception,
            "other": self.other,
        }


@dataclass(frozen=True, slots=True)
class Percentiles:
    """Latency percentiles using the documented nearest-rank method."""

    p50: float | None
    p95: float | None
    p99: float | None
    maximum: float | None

    def as_dict(self) -> dict[str, float | None]:
        return {
            "p50": self.p50,
            "p95": self.p95,
            "p99": self.p99,
            "max": self.maximum,
        }

    @classmethod
    def from_values(cls, values: Sequence[float]) -> Percentiles:
        return cls(
            p50=percentile(values, 50.0),
            p95=percentile(values, 95.0),
            p99=percentile(values, 99.0),
            maximum=max(values) if values else None,
        )


@dataclass(frozen=True, slots=True)
class RunSummary:
    """Serialisable capacity evidence for one run."""

    capacity_run_id: str
    seed: int
    load: dict[str, object]
    stats: RunStats
    error_code_distribution: dict[str, int]
    status_code_distribution: dict[str, int]
    percentiles: Percentiles
    throughput: float
    started_at: str
    finished_at: str
    elapsed_seconds: float
    python_version: str
    postgres_version: str | None
    results: tuple[RequestResult, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "capacity_run_id": self.capacity_run_id,
            "seed": self.seed,
            "python_version": self.python_version,
            "postgres_version": self.postgres_version,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_seconds": self.elapsed_seconds,
            "load": self.load,
            "stats": self.stats.as_dict(),
            "error_code_distribution": self.error_code_distribution,
            "status_code_distribution": self.status_code_distribution,
            "percentiles": self.percentiles.as_dict(),
            "throughput": self.throughput,
        }

    def write_json(self, path: Path) -> None:
        path.write_text(
            json.dumps(self.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def write_csv(self, path: Path) -> None:
        write_results_csv(path, self.results)


def build_load_plan(
    *,
    run_id: str,
    user_count: int,
    total_requests: int,
    seed: int,
    request_type: str = "create",
    per_user_concurrency: int = 1,
) -> LoadPlan:
    """Build a deterministic plan with balanced user assignment.

    The user sequence is round-robin and then shuffled with ``random.Random``;
    the same seed always produces the same plan, and every user receives either
    ``floor`` or ``ceil`` of ``total_requests / user_count`` requests.
    """
    if not run_id.strip():
        raise ValueError("run_id must not be empty")
    if user_count < 1:
        raise ValueError("user_count must be at least 1")
    if total_requests < 1:
        raise ValueError("total_requests must be at least 1")
    if per_user_concurrency < 1:
        raise ValueError("per_user_concurrency must be at least 1")
    if not request_type.strip():
        raise ValueError("request_type must not be empty")

    user_sequence = [index % user_count for index in range(total_requests)]
    random.Random(seed).shuffle(user_sequence)
    requests = tuple(
        LoadRequest(
            index=index,
            user_index=user_index,
            user_key=f"u{user_index:04d}",
            request_type=request_type,
        )
        for index, user_index in enumerate(user_sequence)
    )
    return LoadPlan(
        run_id=run_id,
        seed=seed,
        user_count=user_count,
        per_user_concurrency=per_user_concurrency,
        request_type=request_type,
        requests=requests,
    )


def percentile(values: Sequence[float], p: float) -> float | None:
    """Return the nearest-rank percentile, or ``None`` for an empty sample.

    Rank is ``ceil(p / 100 * n)`` and the result is the item at that 1-based
    rank. This is deliberately not linear interpolation, so boundary behaviour
    is stable and easy to test.
    """
    if not 0 < p <= 100:
        raise ValueError("percentile must be in (0, 100]")
    if not values:
        return None
    ordered = sorted(values)
    rank = math.ceil(p * len(ordered) / 100.0)
    return float(ordered[max(0, rank - 1)])


def _is_success(outcome: RequestOutcome) -> bool:
    return 200 <= outcome.status_code < 300 and (
        outcome.business_code is None or outcome.business_code in SUCCESS_BUSINESS_CODES
    )


def _result_category(result: RequestResult) -> str:
    if result.timed_out:
        return "timeout"
    if result.exception_type is not None:
        return "exception"
    if result.business_code == LOCK_TIMEOUT_CODE:
        return "50301"
    if result.business_code in CAPACITY_REJECTION_CODES:
        return str(result.business_code)
    if result.success:
        return "success"
    if result.status_code is not None and result.status_code >= 500:
        return "other_5xx"
    return "other"


def build_stats(
    results: Sequence[RequestResult | None],
    *,
    total_requests: int | None = None,
) -> RunStats:
    """Classify every completed result and account for unstarted plan items."""
    total = len(results) if total_requests is None else total_requests
    if total < len(results):
        raise ValueError("total_requests cannot be smaller than the result list")
    completed = [result for result in results if result is not None]
    counts = Counter(_result_category(result) for result in completed)
    return RunStats(
        total=total,
        completed=len(completed),
        skipped=total - len(completed),
        success=counts["success"],
        rejected=counts["42902"] + counts["42903"] + counts["42904"],
        code_42902=counts["42902"],
        code_42903=counts["42903"],
        code_42904=counts["42904"],
        code_50301=counts["50301"],
        other_5xx=counts["other_5xx"],
        timeout=counts["timeout"],
        exception=counts["exception"],
        other=counts["other"],
    )


def _distribution(values: Sequence[str]) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def business_code_distribution(
    results: Sequence[RequestResult | None],
) -> dict[str, int]:
    return _distribution(
        [
            str(result.business_code)
            for result in results
            if result is not None and result.business_code is not None
        ]
    )


def status_code_distribution(
    results: Sequence[RequestResult | None],
) -> dict[str, int]:
    return _distribution(
        [
            str(result.status_code)
            for result in results
            if result is not None and result.status_code is not None
        ]
    )


async def _execute_one(
    request: LoadRequest,
    request_fn: Callable[[LoadRequest], Awaitable[RequestOutcome]],
    request_timeout_seconds: float,
) -> RequestResult:
    started = time.perf_counter()
    try:
        outcome = await asyncio.wait_for(
            request_fn(request),
            timeout=request_timeout_seconds,
        )
    except TimeoutError:
        return RequestResult(
            index=request.index,
            user_key=request.user_key,
            request_type=request.request_type,
            status_code=None,
            business_code=None,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
            success=False,
            timed_out=True,
            exception_type=None,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - request isolation is intentional
        return RequestResult(
            index=request.index,
            user_key=request.user_key,
            request_type=request.request_type,
            status_code=None,
            business_code=None,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
            success=False,
            timed_out=False,
            exception_type=type(exc).__name__,
        )
    return RequestResult(
        index=request.index,
        user_key=request.user_key,
        request_type=request.request_type,
        status_code=outcome.status_code,
        business_code=outcome.business_code,
        elapsed_ms=(time.perf_counter() - started) * 1000.0,
        success=_is_success(outcome),
        timed_out=False,
        exception_type=None,
    )


async def run_load(
    plan: LoadPlan,
    request_fn: Callable[[LoadRequest], Awaitable[RequestOutcome]],
    *,
    global_concurrency: int | None = None,
    request_timeout_seconds: float = 30.0,
    duration_seconds: float | None = None,
    postgres_version: str | None = None,
) -> RunSummary:
    """Execute a bounded load plan and return serialisable evidence.

    ``duration_seconds`` is an optional wall-clock guard. When it expires,
    unstarted plan items remain ``None`` and are reported as ``skipped``; they
    are not executed later. Throughput is completed requests divided by the
    measured wall-clock duration.
    """
    if request_timeout_seconds <= 0:
        raise ValueError("request_timeout_seconds must be positive")
    if duration_seconds is not None and duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive when provided")
    if global_concurrency is not None and global_concurrency < 1:
        raise ValueError("global_concurrency must be at least 1")

    effective_global = global_concurrency or plan.user_count * plan.per_user_concurrency
    worker_count = min(plan.total_requests, effective_global)
    user_semaphores = {
        user_index: asyncio.Semaphore(plan.per_user_concurrency)
        for user_index in range(plan.user_count)
    }
    queue: asyncio.Queue[LoadRequest] = asyncio.Queue()
    for request in plan.requests:
        queue.put_nowait(request)

    results: list[RequestResult | None] = [None] * plan.total_requests
    started_monotonic = time.monotonic()
    deadline = started_monotonic + duration_seconds if duration_seconds is not None else None
    started_at = datetime.now(UTC).isoformat()

    async def worker() -> None:
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                return
            try:
                request = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                async with user_semaphores[request.user_index]:
                    if deadline is not None and time.monotonic() >= deadline:
                        return
                    results[request.index] = await _execute_one(
                        request,
                        request_fn,
                        request_timeout_seconds,
                    )
            finally:
                queue.task_done()

    tasks = [
        asyncio.create_task(worker(), name=f"capacity-worker-{index}")
        for index in range(worker_count)
    ]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    finished_monotonic = time.monotonic()
    finished_at = datetime.now(UTC).isoformat()
    elapsed_seconds = max(0.0, finished_monotonic - started_monotonic)
    stats = build_stats(results, total_requests=plan.total_requests)
    return RunSummary(
        capacity_run_id=plan.run_id,
        seed=plan.seed,
        load={
            "user_count": plan.user_count,
            "per_user_concurrency": plan.per_user_concurrency,
            "total_requests": plan.total_requests,
            "request_type": plan.request_type,
            "global_concurrency": worker_count,
            "request_timeout_seconds": request_timeout_seconds,
            "duration_seconds": duration_seconds,
        },
        stats=stats,
        error_code_distribution=business_code_distribution(results),
        status_code_distribution=status_code_distribution(results),
        percentiles=Percentiles.from_values(
            [result.elapsed_ms for result in results if result is not None]
        ),
        throughput=(stats.completed / elapsed_seconds if elapsed_seconds > 0 else 0.0),
        started_at=started_at,
        finished_at=finished_at,
        elapsed_seconds=elapsed_seconds,
        python_version=platform.python_version(),
        postgres_version=postgres_version,
        results=tuple(result for result in results if result is not None),
    )


def write_results_csv(path: Path, results: Sequence[RequestResult | None]) -> None:
    """Write request-level evidence with no bodies, headers, tokens or secrets."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for result in results:
            if result is None:
                continue
            writer.writerow(
                {
                    "index": result.index,
                    "user_key": result.user_key,
                    "request_type": result.request_type,
                    "status_code": result.status_code,
                    "business_code": result.business_code,
                    "elapsed_ms": f"{result.elapsed_ms:.3f}",
                    "success": int(result.success),
                    "timed_out": int(result.timed_out),
                    "exception_type": result.exception_type,
                }
            )


__all__ = [
    "CAPACITY_REJECTION_CODES",
    "CSV_FIELDS",
    "LOCK_TIMEOUT_CODE",
    "LoadPlan",
    "LoadRequest",
    "Percentiles",
    "RequestOutcome",
    "RequestResult",
    "RunStats",
    "RunSummary",
    "build_load_plan",
    "build_stats",
    "business_code_distribution",
    "new_capacity_run_id",
    "percentile",
    "run_load",
    "status_code_distribution",
    "write_results_csv",
]
