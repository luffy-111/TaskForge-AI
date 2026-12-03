"""04-D-3-BI: budget inheritance from a stopped parent batch (deterministic)."""

from __future__ import annotations

import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from scripts.acceptance_04d3.ledger import (
    AcceptanceLedger,
    InheritanceExpectations,
)
from scripts.acceptance_04d3.policy import (
    ESTIMATED_AUTHORIZED,
    AcceptanceBudgetRejected,
    AcceptanceLedgerConflict,
    AcceptanceLedgerError,
)
from tests.acceptance_04d3.support import make_policy

PARENT = "d3w-2026-12-01"
CHILD = "d3w-2026-12-01-bi-01"
STOP_REASON = "provider_terminal_failure:retry_budget_exhausted"


def _reserve(
    ledger: AcceptanceLedger, task_id: str, input_reserve: int, output_reserve: int
) -> Any:
    return ledger.reserve(
        task_id=task_id,
        run_id=f"run-{uuid.uuid4()}",
        purpose="provider_http_attempt",
        request_fingerprint="f" * 64,
        input_reserve=input_reserve,
        output_reserve=output_reserve,
    )


def _confirmed(
    ledger: AcceptanceLedger,
    task_id: str,
    input_reserve: int,
    output_reserve: int,
    usage: tuple[int, int, int],
) -> None:
    reservation = _reserve(ledger, task_id, input_reserve, output_reserve)
    ledger.mark_sent(reservation.attempt_id)
    ledger.record_response(reservation.attempt_id, 200)
    ledger.confirm(
        reservation.attempt_id,
        prompt_tokens=usage[0],
        completion_tokens=usage[1],
        total_tokens=usage[2],
        usage_reported=True,
    )


def _failed(
    ledger: AcceptanceLedger, task_id: str, input_reserve: int, output_reserve: int
) -> None:
    reservation = _reserve(ledger, task_id, input_reserve, output_reserve)
    ledger.mark_sent(reservation.attempt_id)
    ledger.record_response(reservation.attempt_id, 401)
    ledger.fail(reservation.attempt_id, error_class="AuthenticationError")


def _uncertain(
    ledger: AcceptanceLedger, task_id: str, input_reserve: int, output_reserve: int
) -> None:
    reservation = _reserve(ledger, task_id, input_reserve, output_reserve)
    ledger.mark_sent(reservation.attempt_id)
    ledger.fail(
        reservation.attempt_id,
        error_class="ReadTimeout",
        uncertain_reason="transport_error",
    )


def build_parent(path: Path) -> Path:
    """Synthetic equivalent of the audited 12-attempt parent batch."""
    ledger = AcceptanceLedger.initialize(
        path,
        make_policy(
            batch_id=PARENT,
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    )
    try:
        _failed(ledger, "run01-q1", 1556, 512)
        _failed(ledger, "run02-q1", 1556, 512)
        _confirmed(ledger, "run03-q1", 1556, 512, (621, 313, 934))
        _confirmed(ledger, "run03-q1", 2680, 512, (1458, 352, 1810))
        _confirmed(ledger, "run03-q2", 1642, 512, (643, 491, 1134))
        _confirmed(ledger, "run03-q2", 3473, 512, (2161, 366, 2527))
        _confirmed(ledger, "run03-q3", 1617, 512, (631, 501, 1132))
        _confirmed(ledger, "run03-q3", 3669, 512, (2312, 415, 2727))
        _confirmed(ledger, "run04-q1", 1556, 512, (621, 299, 920))
        _confirmed(ledger, "run04-q1", 2596, 512, (1460, 293, 1753))
        _confirmed(ledger, "run05-q2", 1642, 512, (643, 512, 1155))
        _uncertain(ledger, "run06-q2", 1643, 4096)
        ledger.stop(STOP_REASON)
    finally:
        ledger.close()
    return path


def _inherit(path: Path, child: str = CHILD) -> Any:
    return AcceptanceLedger.inherit_remaining_budget(
        path,
        parent_batch_id=PARENT,
        child_batch_id=child,
    )


def _attempt_rows(path: Path, batch_id: str) -> list[dict[str, Any]]:
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    try:
        return [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM attempts WHERE batch_id = ? ORDER BY created_at, attempt_id",
                (batch_id,),
            ).fetchall()
        ]
    finally:
        connection.close()


def _table_count(path: Path, table: str) -> int:
    connection = sqlite3.connect(str(path))
    try:
        return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        connection.close()


def _raw_meta(path: Path) -> dict[str, Any]:
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    try:
        return dict(connection.execute("SELECT * FROM meta WHERE id = 1").fetchone())
    finally:
        connection.close()


# ------------------------------------------------------------------ T01
def test_t01_normal_inheritance(tmp_path: Path) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")
    parent_rows_before = _attempt_rows(path, PARENT)
    result = _inherit(path)
    assert result.parent_batch_id == PARENT
    assert result.child_batch_id == CHILD
    assert result.inherited_attempts == 18
    assert result.inherited_tokens == 36_033
    assert result.uncertain_attempts_carried_as_consumed == 1
    assert result.source_snapshot_hash
    assert result.audit_id > 0
    assert _raw_meta(path)["batch_status"] == "stopped"
    assert _attempt_rows(path, PARENT) == parent_rows_before

    child = AcceptanceLedger.open_existing(path, CHILD)
    try:
        assert child.is_inherited
        assert child.parent_batch_id == PARENT
        assert child.policy.batch_attempt_limit == 18
        assert child.policy.batch_token_limit == 36_033
        assert child.policy.task_attempt_limit == 6
        assert child.policy.task_token_limit == 20_000
        assert child.policy.token_policy == ESTIMATED_AUTHORIZED
        record = child.inheritance_record()
        assert record is not None
        assert record["source_snapshot_hash"] == result.source_snapshot_hash
        metrics = child.metrics()
        assert metrics.batch_status == "open"
        assert metrics.reserved_attempts == 0
        assert metrics.batch_remaining_attempts == 18
        assert metrics.batch_remaining_tokens == 36_033
        child.assert_real_execution_allowed()
    finally:
        child.close()


# ------------------------------------------------------------------ T02
def test_t02_uncertain_is_carried_as_consumed_without_refund(tmp_path: Path) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")
    parent_rows_before = _attempt_rows(path, PARENT)
    _inherit(path)
    parent_rows_after = _attempt_rows(path, PARENT)
    assert parent_rows_after == parent_rows_before
    uncertain = [row for row in parent_rows_after if row["status"] == "uncertain"]
    assert len(uncertain) == 1
    assert uncertain[0]["total_reserve"] == 5_739
    assert uncertain[0]["total_tokens"] is None
    assert uncertain[0]["uncertain_reason"] == "transport_error"

    parent = AcceptanceLedger.open_existing(path, PARENT)
    try:
        metrics = parent.metrics()
        assert metrics.uncertain_attempts == 1
        assert metrics.batch_remaining_tokens == 36_033
        assert metrics.unresolved_attempts == 1
    finally:
        parent.close()
    child = AcceptanceLedger.open_existing(path, CHILD)
    try:
        assert child.metrics().reserved_attempts == 0
        assert child.metrics().batch_remaining_tokens == 36_033
    finally:
        child.close()
    # No refund table/record exists; the audit only carries the count.
    connection = sqlite3.connect(str(path))
    try:
        assert not connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%refund%'"
        ).fetchall()
    finally:
        connection.close()


# ------------------------------------------------------------------ T03
def test_t03_second_inheritance_is_rejected(tmp_path: Path) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    with pytest.raises(AcceptanceLedgerConflict, match="already inherited"):
        _inherit(path, child="d3w-2026-12-01-bi-02")
    assert _table_count(path, "child_batches") == 1
    assert _table_count(path, "inheritance_audit") == 1


# ------------------------------------------------------------------ T04
def test_t04_concurrent_inheritance_allows_exactly_one(tmp_path: Path) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")

    def attempt(child: str) -> str:
        try:
            _inherit(path, child=child)
            return "ok"
        except (AcceptanceLedgerError, AcceptanceBudgetRejected):
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ["d3w-2026-12-01-bi-a", "d3w-2026-12-01-bi-b"]))
    assert sorted(results) == ["ok", "rejected"]
    assert _table_count(path, "child_batches") == 1
    assert _table_count(path, "inheritance_audit") == 1


# ------------------------------------------------------------------ T05
def test_t05_midway_failure_rolls_back_child_and_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")
    parent_rows = _attempt_rows(path, PARENT)

    def boom(*_args: Any, **_kwargs: Any) -> int:
        raise RuntimeError("injected audit failure")

    monkeypatch.setattr(AcceptanceLedger, "_insert_inheritance_audit", staticmethod(boom))
    with pytest.raises(RuntimeError, match="injected"):
        _inherit(path)
    assert _table_count(path, "child_batches") == 0
    assert _table_count(path, "inheritance_audit") == 0
    assert _raw_meta(path)["batch_status"] == "stopped"
    assert _attempt_rows(path, PARENT) == parent_rows


# ------------------------------------------------------------------ T06
def test_t06_restart_preserves_one_time_inheritance(tmp_path: Path) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    reopened = AcceptanceLedger.open_existing(path, CHILD)
    try:
        assert reopened.is_inherited
        assert reopened.inheritance_record() is not None
        assert reopened.policy.batch_attempt_limit == 18
        assert reopened.policy.batch_token_limit == 36_033
    finally:
        reopened.close()
    with pytest.raises(AcceptanceLedgerConflict):
        _inherit(path, child="d3w-2026-12-01-bi-after-restart")
    assert _table_count(path, "child_batches") == 1


# ------------------------------------------------------------------ T07
def test_t07_identity_validation(tmp_path: Path) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")
    with pytest.raises(AcceptanceLedgerError, match="approved inheritance source"):
        AcceptanceLedger.inherit_remaining_budget(
            path,
            parent_batch_id="wrong-batch",
            child_batch_id=CHILD,
        )
    with pytest.raises(AcceptanceLedgerError, match="differ"):
        AcceptanceLedger.inherit_remaining_budget(
            path,
            parent_batch_id=PARENT,
            child_batch_id=PARENT,
        )
    with pytest.raises(AcceptanceLedgerError, match="invalid"):
        AcceptanceLedger.inherit_remaining_budget(
            path,
            parent_batch_id=PARENT,
            child_batch_id="bad child!",
        )
    assert _table_count(path, "child_batches") == 0


# ------------------------------------------------------------------ T08
def _tamper(path: Path, sql: str, args: tuple[Any, ...] = ()) -> None:
    connection = sqlite3.connect(str(path))
    try:
        connection.execute(sql, args)
        connection.commit()
    finally:
        connection.close()


def test_t08_budget_tampering_is_rejected(tmp_path: Path) -> None:
    cases: list[tuple[str, str, tuple[Any, ...]]] = [
        ("attempts", "UPDATE meta SET batch_attempt_limit = 29", ()),
        ("tokens", "UPDATE meta SET batch_token_limit = 59999", ()),
        (
            "usage",
            "UPDATE attempts SET total_tokens = total_tokens + 1 "
            "WHERE attempt_id = (SELECT attempt_id FROM attempts "
            "WHERE status = 'confirmed' ORDER BY attempt_id LIMIT 1)",
            (),
        ),
        (
            "reserve",
            "UPDATE attempts SET total_reserve = total_reserve + 1 " "WHERE status = 'uncertain'",
            (),
        ),
        (
            "classification",
            "DELETE FROM attempts WHERE attempt_id = (SELECT attempt_id FROM attempts WHERE status = 'confirmed' LIMIT 1)",
            (),
        ),
    ]
    for index, (_name, sql, args) in enumerate(cases):
        path = build_parent(tmp_path / f"ledger-{index}.sqlite")
        _tamper(path, sql, args)
        with pytest.raises(AcceptanceLedgerError):
            _inherit(path, child=f"d3w-2026-12-01-tamper-{index}")
        assert _table_count(path, "child_batches") == 0


# ------------------------------------------------------------------ T09
def test_t09_corrupt_or_incomplete_ledger_fails_closed(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_bytes(b"not a sqlite database")
    with pytest.raises(AcceptanceLedgerError):
        _inherit(corrupt)

    empty = tmp_path / "empty.sqlite"
    connection = sqlite3.connect(str(empty))
    connection.execute("CREATE TABLE meta (id INTEGER PRIMARY KEY)")
    connection.commit()
    connection.close()
    with pytest.raises(AcceptanceLedgerError, match="meta row"):
        _inherit(empty)

    incomplete = tmp_path / "incomplete-audit.sqlite"
    build_parent(incomplete)
    raw = sqlite3.connect(str(incomplete))
    raw.execute("DROP TABLE inheritance_audit")
    raw.execute("CREATE TABLE inheritance_audit (id INTEGER)")
    raw.commit()
    raw.close()
    with pytest.raises(AcceptanceLedgerError):
        _inherit(incomplete)


# ------------------------------------------------------------------ T10
def test_t10_child_batch_budget_boundaries(tmp_path: Path) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    child = AcceptanceLedger.open_existing(path, CHILD)
    try:
        with pytest.raises(AcceptanceBudgetRejected, match="batch token"):
            _reserve(child, "task-a", 1, 36_033)
        with pytest.raises(AcceptanceBudgetRejected, match="task token"):
            _reserve(child, "task-a", 1, 20_000)

        for _ in range(6):
            reservation = _reserve(child, "task-a", 1, 1)
            child.mark_not_sent(reservation.attempt_id, "test")
        with pytest.raises(AcceptanceBudgetRejected, match="task HTTP attempt"):
            _reserve(child, "task-a", 1, 1)

        for index in range(12):
            reservation = _reserve(child, f"fill-{index}", 1, 1)
            child.mark_not_sent(reservation.attempt_id, "test")
        metrics = child.metrics()
        assert metrics.reserved_attempts == 18
        assert metrics.batch_remaining_attempts == 0
        assert metrics.batch_remaining_tokens == 36_033 - 36
        with pytest.raises(AcceptanceBudgetRejected, match="batch HTTP attempt"):
            _reserve(child, "overflow", 1, 1)
        child.assert_real_execution_allowed()
    finally:
        child.close()


# ------------------------------------------------------------------ T11
def test_t11_inheritance_audit_is_append_only(tmp_path: Path) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    connection = sqlite3.connect(str(path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("UPDATE inheritance_audit SET inherited_tokens = 1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM inheritance_audit")
    finally:
        connection.close()
    assert _table_count(path, "inheritance_audit") == 1
    record = sqlite3.connect(str(path))
    try:
        tokens = record.execute("SELECT inherited_tokens FROM inheritance_audit").fetchone()[0]
    finally:
        record.close()
    assert tokens == 36_033


# ------------------------------------------------------------------ T12
def test_t12_failure_before_child_insert_leaves_no_partial_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = build_parent(tmp_path / "ledger.sqlite")
    parent_rows = _attempt_rows(path, PARENT)

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("injected child failure")

    monkeypatch.setattr(AcceptanceLedger, "_insert_inherited_child", staticmethod(boom))
    with pytest.raises(RuntimeError, match="injected"):
        _inherit(path)
    assert _table_count(path, "child_batches") == 0
    assert _table_count(path, "inheritance_audit") == 0
    assert _raw_meta(path)["batch_status"] == "stopped"
    assert _attempt_rows(path, PARENT) == parent_rows


def test_inheritance_expectations_are_pinned() -> None:
    expected = InheritanceExpectations()
    assert expected.remaining_attempts == 18
    assert expected.remaining_tokens == 36_033
    assert (
        expected.confirmed_tokens
        + expected.failed_reserve_tokens
        + (expected.uncertain_reserve_tokens)
        == 23_967
    )
