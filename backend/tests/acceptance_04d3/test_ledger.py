"""T01-T05, T07, T10-T15 and ledger-lifecycle acceptance tests."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from scripts.acceptance_04d3.ledger import (
    AcceptanceLedger,
)
from scripts.acceptance_04d3.policy import (
    AcceptanceBudgetRejected,
    AcceptanceLedgerConflict,
    AcceptanceLedgerError,
    AcceptanceUsageError,
)
from tests.acceptance_04d3.support import make_policy


def _reserve(
    ledger: AcceptanceLedger,
    *,
    task_id: str = "task-1",
    run_id: str = "run-1",
    input_reserve: int = 60,
    output_reserve: int = 40,
):
    return ledger.reserve(
        task_id=task_id,
        run_id=run_id,
        purpose="planner",
        request_fingerprint="f" * 64,
        input_reserve=input_reserve,
        output_reserve=output_reserve,
    )


def test_resume_recoverable_provider_stop_preserves_budget(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(
        tmp_path / "ledger.sqlite",
        make_policy(token_policy="ESTIMATED_AUTHORIZED", authorized=True),
    )
    try:
        reservation = _reserve(ledger)
        ledger.mark_sent(reservation.attempt_id)
        ledger.fail(reservation.attempt_id, error_class="ProviderAuthError")
        ledger.stop("provider_terminal_failure:provider_authentication_error")
        before = ledger.metrics()
        assert before.batch_status == "stopped"
        assert before.batch_remaining_attempts == 29
        result = ledger.resume_stopped(
            confirmed_batch_id="batch-test-01",
            reason="operator approved retry after credential correction",
        )
        after = ledger.metrics()
        assert result["remaining_attempts"] == 29
        assert result["previous_stop_reason"] == (
            "provider_terminal_failure:provider_authentication_error"
        )
        assert after.batch_status == "open"
        assert after.reserved_attempts == 1
        assert after.batch_remaining_attempts == 29
        assert after.batch_remaining_tokens == before.batch_remaining_tokens
        rows = ledger._conn.execute("SELECT * FROM recovery_log").fetchall()
        assert len(rows) == 1
        ledger.assert_real_execution_allowed()
    finally:
        ledger.close()


def test_resume_rejects_non_recoverable_stop(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(
        tmp_path / "ledger.sqlite",
        make_policy(token_policy="ESTIMATED_AUTHORIZED", authorized=True),
    )
    try:
        ledger.stop("redirect_not_followed")
        with pytest.raises(AcceptanceLedgerError, match="not recoverable"):
            ledger.resume_stopped(confirmed_batch_id="batch-test-01", reason="retry")
        assert ledger.metrics().batch_status == "stopped"
    finally:
        ledger.close()


def test_resume_rejects_unresolved_attempt(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(
        tmp_path / "ledger.sqlite",
        make_policy(token_policy="ESTIMATED_AUTHORIZED", authorized=True),
    )
    try:
        _reserve(ledger)
        ledger.stop("provider_terminal_failure:provider_authentication_error")
        with pytest.raises(AcceptanceLedgerError, match="unresolved attempts"):
            ledger.resume_stopped(confirmed_batch_id="batch-test-01", reason="retry")
        assert ledger.metrics().batch_status == "stopped"
    finally:
        ledger.close()


def test_resume_rejects_wrong_batch_confirmation(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(
        tmp_path / "ledger.sqlite",
        make_policy(token_policy="ESTIMATED_AUTHORIZED", authorized=True),
    )
    try:
        ledger.stop("provider_terminal_failure:provider_authentication_error")
        with pytest.raises(AcceptanceLedgerError, match="identity"):
            ledger.resume_stopped(confirmed_batch_id="other-batch", reason="retry")
    finally:
        ledger.close()


def test_t01_reserve_send_confirm_and_usage(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    try:
        reservation = _reserve(ledger)
        assert ledger.metrics().reserved_attempts == 1
        assert ledger.metrics().transport_started_attempts == 0
        ledger.mark_sent(reservation.attempt_id)
        ledger.record_response(reservation.attempt_id, 200)
        result = ledger.confirm(
            reservation.attempt_id,
            prompt_tokens=11,
            completion_tokens=7,
            total_tokens=18,
            usage_reported=True,
        )
        assert result.status == "confirmed"
        metrics = ledger.metrics()
        assert metrics.reserved_attempts == 1
        assert metrics.transport_started_attempts == 1
        assert metrics.http_responses_received == 1
        assert metrics.usage_confirmed_attempts == 1
        assert metrics.uncertain_attempts == 0
        assert metrics.batch_remaining_attempts == 29
        assert metrics.batch_remaining_tokens == 60_000 - 18
    finally:
        ledger.close()


def test_t02_seventh_task_attempt_is_rejected_before_insert(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    try:
        for _ in range(6):
            item = _reserve(ledger)
            ledger.mark_not_sent(item.attempt_id, "setup")
        with pytest.raises(AcceptanceBudgetRejected, match="task HTTP attempt"):
            _reserve(ledger)
        assert ledger.metrics().reserved_attempts == 6
        assert ledger.metrics().blocked_attempts == 1
    finally:
        ledger.close()


def test_t03_thirty_first_batch_attempt_is_rejected(tmp_path: Path) -> None:
    policy = make_policy(batch_attempt_limit=30, task_attempt_limit=6)
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", policy)
    try:
        # 30 attempts spread across 5 tasks; each task stays within 6.
        for index in range(30):
            item = _reserve(ledger, task_id=f"task-{index // 6}")
            ledger.mark_not_sent(item.attempt_id, "setup")
        with pytest.raises(AcceptanceBudgetRejected, match="batch HTTP attempt"):
            _reserve(ledger, task_id="task-extra")
        assert ledger.metrics().reserved_attempts == 30
    finally:
        ledger.close()


def test_t04_task_token_reservation_limit(tmp_path: Path) -> None:
    policy = make_policy(task_token_limit=150)
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", policy)
    try:
        first = _reserve(ledger, input_reserve=60, output_reserve=40)
        ledger.mark_not_sent(first.attempt_id, "setup")
        with pytest.raises(AcceptanceBudgetRejected, match="task token"):
            _reserve(ledger, input_reserve=60, output_reserve=40)
        assert ledger.metrics().reserved_attempts == 1
    finally:
        ledger.close()


def test_t05_batch_token_reservation_limit(tmp_path: Path) -> None:
    policy = make_policy(batch_token_limit=150)
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", policy)
    try:
        first = _reserve(ledger, task_id="a", input_reserve=60, output_reserve=40)
        ledger.mark_not_sent(first.attempt_id, "setup")
        with pytest.raises(AcceptanceBudgetRejected, match="batch token"):
            _reserve(ledger, task_id="b", input_reserve=60, output_reserve=40)
        assert ledger.metrics().reserved_attempts == 1
    finally:
        ledger.close()


def test_t07_concurrent_last_attempt_reserves_exactly_one(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite"
    policy = make_policy(batch_attempt_limit=1)
    first = AcceptanceLedger.initialize(path, policy)
    second = AcceptanceLedger.open_existing(path, policy.batch_id)

    def attempt(ledger: AcceptanceLedger, task_id: str) -> str:
        try:
            _reserve(ledger, task_id=task_id)
            return "ok"
        except AcceptanceBudgetRejected:
            return "rejected"

    async def run() -> list[str]:
        return await asyncio.gather(
            asyncio.to_thread(attempt, first, "task-a"),
            asyncio.to_thread(attempt, second, "task-b"),
        )

    try:
        results = asyncio.run(run())
        assert sorted(results) == ["ok", "rejected"]
        assert first.metrics().reserved_attempts == 1
    finally:
        first.close()
        second.close()


def test_t10_duplicate_confirm_is_idempotent(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    try:
        reservation = _reserve(ledger)
        ledger.mark_sent(reservation.attempt_id)
        first = ledger.confirm(
            reservation.attempt_id,
            prompt_tokens=5,
            completion_tokens=5,
            total_tokens=10,
            usage_reported=True,
        )
        second = ledger.confirm(
            reservation.attempt_id,
            prompt_tokens=5,
            completion_tokens=5,
            total_tokens=10,
            usage_reported=True,
        )
        assert first.status == "confirmed"
        assert second.status == "already_confirmed"
        assert ledger.metrics().usage_confirmed_attempts == 1
    finally:
        ledger.close()


def test_t11_inconsistent_usage_stops_batch(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    try:
        reservation = _reserve(ledger)
        ledger.mark_sent(reservation.attempt_id)
        with pytest.raises(AcceptanceUsageError, match="total"):
            ledger.confirm(
                reservation.attempt_id,
                prompt_tokens=5,
                completion_tokens=5,
                total_tokens=20,
                usage_reported=True,
            )
        metrics = ledger.metrics()
        assert metrics.batch_status == "stopped"
        with pytest.raises(AcceptanceBudgetRejected, match="stopped"):
            _reserve(ledger)
    finally:
        ledger.close()


def test_t12_actual_usage_over_reservation_stops(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    try:
        reservation = _reserve(ledger, input_reserve=5, output_reserve=5)
        ledger.mark_sent(reservation.attempt_id)
        with pytest.raises(AcceptanceUsageError, match="exceeds"):
            ledger.confirm(
                reservation.attempt_id,
                prompt_tokens=50,
                completion_tokens=50,
                total_tokens=100,
                usage_reported=True,
            )
        assert ledger.metrics().batch_status == "stopped"
    finally:
        ledger.close()


def test_t13_restart_inherits_budget_and_rejects_new_batch(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite"
    policy = make_policy(batch_attempt_limit=3)
    ledger = AcceptanceLedger.initialize(path, policy)
    reservation = _reserve(ledger)
    ledger.mark_sent(reservation.attempt_id)
    ledger.confirm(
        reservation.attempt_id,
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        usage_reported=True,
    )
    ledger.close()

    reopened = AcceptanceLedger.open_existing(path, policy.batch_id)
    try:
        assert reopened.metrics().batch_remaining_attempts == 2
        _reserve(reopened)
        with pytest.raises(AcceptanceLedgerConflict):
            AcceptanceLedger.initialize(path, make_policy(batch_id="another-batch"))
    finally:
        reopened.close()


def test_t14_corrupt_ledger_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite"
    path.write_bytes(b"this is not a sqlite ledger")
    with pytest.raises(AcceptanceLedgerError):
        AcceptanceLedger.open_existing(path, "batch-test-01")


def test_t15_unresolved_attempt_blocks_resume(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite"
    policy = make_policy()
    ledger = AcceptanceLedger.initialize(path, policy)
    _reserve(ledger)
    ledger.close()

    reopened = AcceptanceLedger.open_existing(path, policy.batch_id)
    try:
        with pytest.raises(AcceptanceBudgetRejected, match="unresolved"):
            _reserve(reopened)
        assert reopened.metrics().unresolved_attempts == 1
    finally:
        reopened.close()


def test_switching_task_or_run_does_not_reset_batch_budget(tmp_path: Path) -> None:
    policy = make_policy(batch_attempt_limit=2)
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", policy)
    try:
        first = _reserve(ledger, task_id="task-a", run_id="run-a")
        ledger.mark_not_sent(first.attempt_id, "setup")
        second = _reserve(ledger, task_id="task-b", run_id="run-b")
        ledger.mark_not_sent(second.attempt_id, "setup")
        with pytest.raises(AcceptanceBudgetRejected, match="batch HTTP"):
            _reserve(ledger, task_id="task-c", run_id="run-c")
    finally:
        ledger.close()


def test_usage_missing_keeps_reservation_and_stops(tmp_path: Path) -> None:
    ledger = AcceptanceLedger.initialize(tmp_path / "ledger.sqlite", make_policy())
    try:
        reservation = _reserve(ledger)
        ledger.mark_sent(reservation.attempt_id)
        result = ledger.confirm(
            reservation.attempt_id,
            prompt_tokens=None,
            completion_tokens=None,
            total_tokens=None,
            usage_reported=False,
        )
        assert result.status == "missing"
        metrics = ledger.metrics()
        assert metrics.batch_status == "stopped"
        assert metrics.uncertain_attempts == 1
        # Missing Usage never refunds the conservative reservation.
        assert metrics.batch_remaining_tokens <= 60_000 - reservation.total_reserve
    finally:
        ledger.close()
