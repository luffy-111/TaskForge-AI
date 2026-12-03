"""04-D-3-BI hardening: fixed parent, snapshot binding, sealing and path gates."""

from __future__ import annotations

import inspect
import json
import socket
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest
import scripts.acceptance_04d3.run_real as run_real
from scripts.acceptance_04d3 import ESTIMATED_AUTHORIZED, AcceptanceLedger
from scripts.acceptance_04d3.ledger import (
    APPROVED_PARENT_BATCH_ID,
    INHERITANCE_POLICY_VERSION,
    InheritanceExpectations,
)
from scripts.acceptance_04d3.local_qwen import LocalQwenServer
from scripts.acceptance_04d3.policy import (
    AcceptanceBudgetRejected,
    AcceptanceLedgerConflict,
    AcceptanceLedgerError,
)
from scripts.acceptance_04d3.run_real import GateError, _open_ledger, _validate_paths, main
from tests.acceptance_04d3.support import build_audited_parent

CHILD = "d3w-2026-12-01-bi-h01"


def _inherit(path: Path, child: str = CHILD) -> Any:
    return AcceptanceLedger.inherit_remaining_budget(
        path,
        parent_batch_id=APPROVED_PARENT_BATCH_ID,
        child_batch_id=child,
    )


def _rows(path: Path, batch_id: str) -> list[dict[str, Any]]:
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    try:
        return [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM attempts WHERE batch_id = ? ORDER BY attempt_id",
                (batch_id,),
            ).fetchall()
        ]
    finally:
        connection.close()


def _insert_fake_child(path: Path, child_id: str) -> None:
    now = "2026-12-02T00:00:00+00:00"
    connection = sqlite3.connect(str(path))
    try:
        connection.execute(
            "INSERT INTO child_batches (batch_id, parent_batch_id, schema_version, "
            "batch_status, stop_reason, token_policy, token_policy_authorized, "
            "batch_attempt_limit, task_attempt_limit, batch_token_limit, "
            "task_token_limit, blocked_attempts, created_at, updated_at) "
            "VALUES (?, ?, 1, 'open', NULL, ?, 1, 30, 6, 60000, 20000, 0, ?, ?)",
            (child_id, APPROVED_PARENT_BATCH_ID, ESTIMATED_AUTHORIZED, now, now),
        )
        connection.commit()
    finally:
        connection.close()


# ------------------------------------------------------------------ H01
def test_h01_default_policy_child_still_requires_audit(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    fake = "d3w-2026-12-01-bi-default-policy"
    _insert_fake_child(path, fake)
    with pytest.raises(AcceptanceLedgerError, match="audit record is missing"):
        AcceptanceLedger.open_existing(path, fake)
    with pytest.raises(GateError, match="audit record is missing"):
        _open_ledger(path, fake, initialize=False)


# ------------------------------------------------------------------ H02
def test_h02_wrong_parent_batch_is_rejected(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    with pytest.raises(AcceptanceLedgerError, match="approved inheritance source"):
        AcceptanceLedger.inherit_remaining_budget(
            path,
            parent_batch_id="d3w-2026-12-02-other",
            child_batch_id=CHILD,
        )
    with pytest.raises(AcceptanceLedgerError, match="approved inheritance source"):
        AcceptanceLedger.inherit_remaining_budget(
            path,
            parent_batch_id=CHILD,
            child_batch_id="d3w-2026-12-01-bi-h02",
        )


# ------------------------------------------------------------------ H03
def test_h03_parent_snapshot_hash_mismatch_is_rejected(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    connection = sqlite3.connect(str(path))
    try:
        connection.execute(
            "UPDATE attempts SET request_fingerprint = 'tampered-' || request_fingerprint "
            "WHERE attempt_id = (SELECT attempt_id FROM attempts "
            "WHERE batch_id = ? ORDER BY attempt_id LIMIT 1)",
            (APPROVED_PARENT_BATCH_ID,),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(AcceptanceLedgerError, match="snapshot hash mismatch"):
        AcceptanceLedger.open_existing(path, CHILD)


# ------------------------------------------------------------------ H04
def test_h04_parent_cannot_resume_after_inheritance(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    parent = AcceptanceLedger.open_existing(path, APPROVED_PARENT_BATCH_ID)
    try:
        assert parent.metrics().batch_status == "stopped"
    finally:
        parent.close()
    _inherit(path)
    parent = AcceptanceLedger.open_existing(path, APPROVED_PARENT_BATCH_ID)
    try:
        with pytest.raises(AcceptanceLedgerError, match="sealed"):
            parent.resume_stopped(
                confirmed_batch_id=APPROVED_PARENT_BATCH_ID,
                reason="hardening test",
            )
    finally:
        parent.close()


# ------------------------------------------------------------------ H05
def test_h05_parent_cannot_reserve_after_inheritance(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    parent = AcceptanceLedger.open_existing(path, APPROVED_PARENT_BATCH_ID)
    try:
        with pytest.raises(AcceptanceBudgetRejected, match="sealed"):
            parent.reserve(
                task_id="task-after-seal",
                run_id="run-after-seal",
                purpose="provider_http_attempt",
                request_fingerprint="f" * 64,
                input_reserve=1,
                output_reserve=1,
            )
        with pytest.raises(AcceptanceBudgetRejected, match="sealed"):
            parent.assert_real_execution_allowed()
    finally:
        parent.close()


# ------------------------------------------------------------------ H06
def test_h06_expectations_cannot_be_relaxed(tmp_path: Path) -> None:
    signature = inspect.signature(AcceptanceLedger.inherit_remaining_budget)
    assert "expectations" not in signature.parameters
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    with pytest.raises(TypeError):
        AcceptanceLedger.inherit_remaining_budget(  # type: ignore[call-arg]
            path,
            parent_batch_id=APPROVED_PARENT_BATCH_ID,
            child_batch_id="d3w-2026-12-01-bi-h06",
            expectations=InheritanceExpectations(),
        )
    fixed = InheritanceExpectations()
    assert fixed.output_reserve == 4096
    assert fixed.remaining_attempts == 18
    assert fixed.remaining_tokens == 36_033
    assert (
        fixed.confirmed_tokens + fixed.failed_reserve_tokens + (fixed.uncertain_reserve_tokens)
        == 23_967
    )


# ------------------------------------------------------------------ H07
def test_h07_child_batch_cannot_be_used_as_parent(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    child = AcceptanceLedger.open_existing(path, CHILD)
    try:
        child.stop("provider_terminal_failure:hardening")
    finally:
        child.close()
    with pytest.raises(AcceptanceLedgerError, match="approved inheritance source"):
        AcceptanceLedger.inherit_remaining_budget(
            path,
            parent_batch_id=CHILD,
            child_batch_id="d3w-2026-12-01-bi-grandchild",
        )
    with pytest.raises(AcceptanceLedgerConflict):
        AcceptanceLedger.open_existing(path, "d3w-2026-12-01-bi-grandchild")


# ------------------------------------------------------------------ H08/H09
def test_h08_child_budget_update_and_delete_are_rejected(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    connection = sqlite3.connect(str(path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE child_batches SET batch_token_limit = 60000 WHERE batch_id = ?",
                (CHILD,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            connection.execute("DELETE FROM child_batches WHERE batch_id = ?", (CHILD,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("UPDATE inheritance_audit SET inherited_tokens = 1")
    finally:
        connection.close()


def test_h09_child_delete_is_rejected(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    connection = sqlite3.connect(str(path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            connection.execute("DELETE FROM child_batches WHERE batch_id = ?", (CHILD,))
    finally:
        connection.close()
    reopened = AcceptanceLedger.open_existing(path, CHILD)
    try:
        assert reopened.is_inherited
    finally:
        reopened.close()


def test_h08b_missing_trigger_is_rejected(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    _inherit(path)
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("DROP TRIGGER child_batches_immutable_fields")
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(AcceptanceLedgerError, match="triggers are missing"):
        AcceptanceLedger.open_existing(path, CHILD)


# ------------------------------------------------------------------ H10
def test_h10_audit_budget_mismatch_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    original = AcceptanceLedger._insert_inheritance_audit

    def tampered(connection: sqlite3.Connection, **kwargs: Any) -> int:
        kwargs["inherited_tokens"] = int(kwargs["inherited_tokens"]) + 1
        return original(connection, **kwargs)

    monkeypatch.setattr(AcceptanceLedger, "_insert_inheritance_audit", staticmethod(tampered))
    _inherit(path)
    with pytest.raises(AcceptanceLedgerError, match="audit budget mismatch"):
        AcceptanceLedger.open_existing(path, CHILD)


# ------------------------------------------------------------------ H11/H12
def test_h11_wrong_real_ledger_path_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        run_real,
        "PROVIDER_URL",
        "https://maas.qianwenaiapi.com/compatible-mode/v1/chat/completions",
    )
    with pytest.raises(GateError, match="approved acceptance ledger path"):
        _validate_paths(
            APPROVED_PARENT_BATCH_ID,
            "run-01",
            tmp_path / "other.sqlite",
        )


def test_h12_init_ledger_is_rejected_in_real_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        run_real,
        "PROVIDER_URL",
        "https://maas.qianwenaiapi.com/compatible-mode/v1/chat/completions",
    )
    code = main(
        [
            "--run-id",
            "run-01",
            "--ledger",
            str(tmp_path / "new.sqlite"),
            "--init-ledger",
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    assert "init-ledger" in captured.err
    assert not (tmp_path / "new.sqlite").exists()


# ------------------------------------------------------------------ H13/H15
def test_h13_and_h15_restart_keeps_seal_and_history(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    before = _rows(path, APPROVED_PARENT_BATCH_ID)
    _inherit(path)
    after = _rows(path, APPROVED_PARENT_BATCH_ID)
    assert after == before

    reopened = AcceptanceLedger.open_existing(path, CHILD)
    try:
        record = reopened.verify_inheritance()
        assert record["inheritance_policy_version"] == INHERITANCE_POLICY_VERSION
        assert reopened.policy.batch_attempt_limit == 18
        assert reopened.policy.batch_token_limit == 36_033
        reopened.close()
        reopened = AcceptanceLedger.open_existing(path, CHILD)
        assert reopened.is_inherited
    finally:
        reopened.close()

    parent = AcceptanceLedger.open_existing(path, APPROVED_PARENT_BATCH_ID)
    try:
        with pytest.raises(AcceptanceLedgerError, match="sealed"):
            parent.resume_stopped(
                confirmed_batch_id=APPROVED_PARENT_BATCH_ID,
                reason="restart seal test",
            )
    finally:
        parent.close()
    assert _rows(path, APPROVED_PARENT_BATCH_ID) == before


# ------------------------------------------------------------------ H15
def test_h15_parent_attempt_history_is_unchanged(tmp_path: Path) -> None:
    path = build_audited_parent(tmp_path / "ledger.sqlite")
    before = _rows(path, APPROVED_PARENT_BATCH_ID)
    _inherit(path)
    child = AcceptanceLedger.open_existing(path, CHILD)
    try:
        child.verify_inheritance()
    finally:
        child.close()
    assert _rows(path, APPROVED_PARENT_BATCH_ID) == before


# ------------------------------------------------------------------ H14
def _free_port(start: int, stop: int) -> int:
    for port in range(start, stop):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return port
    pytest.skip("no free acceptance port in range")


def test_h14_run_real_completes_through_inherited_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = LocalQwenServer(host="127.0.0.2")
    base_url = server.start()
    path = tmp_path / "ledger.sqlite"
    build_audited_parent(path)
    _inherit(path)
    run_id = f"run-bi-{uuid.uuid4().hex[:8]}"
    backend_port = _free_port(8190, 8200)
    web_port = _free_port(5275, 5350)
    monkeypatch.setattr(run_real, "PROVIDER_URL", base_url + "/chat/completions")
    monkeypatch.setattr(run_real.getpass, "getpass", lambda _prompt: "synthetic-hidden-input-key")
    try:
        code = main(
            [
                "--batch-id",
                CHILD,
                "--run-id",
                run_id,
                "--ledger",
                str(path),
                "--scenarios",
                "Q1",
                "--backend-port",
                str(backend_port),
                "--web-port",
                str(web_port),
            ]
        )
    finally:
        server.stop()
    assert code == 0
    captured = capsys.readouterr()
    assert f'"parent_batch_id": "{APPROVED_PARENT_BATCH_ID}"' in captured.out
    evidence = json.loads((tmp_path / "evidence" / f"{run_id}.json").read_text(encoding="utf-8"))
    assert evidence["batch_id"] == CHILD
    assert evidence["scenarios"][0]["status"] == "completed"
    assert evidence["scenarios"][0]["acceptance"]["verdict"] == "PASS"
    assert evidence["ledger"]["batch_status"] == "open"
    assert evidence["ledger"]["reserved_attempts"] == 2
    connection = sqlite3.connect(str(path))
    try:
        batches = {
            row[0]
            for row in connection.execute("SELECT DISTINCT batch_id FROM attempts").fetchall()
        }
        audits = connection.execute("SELECT COUNT(*) FROM inheritance_audit").fetchone()[0]
    finally:
        connection.close()
    assert batches == {APPROVED_PARENT_BATCH_ID, CHILD}
    assert audits == 1
    assert server.request_count == 2
