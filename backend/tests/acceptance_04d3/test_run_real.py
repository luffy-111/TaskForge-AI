"""Fast local tests for the interactive 04-D-3-W entry (no real Qwen calls)."""

from __future__ import annotations

import json
import socket
import sqlite3
import uuid
from pathlib import Path

import pytest
import scripts.acceptance_04d3.run_real as run_real
from scripts.acceptance_04d3 import ESTIMATED_AUTHORIZED, AcceptanceLedger
from scripts.acceptance_04d3.local_qwen import (
    PLAN_CONTENT,
    Q2_PLAN_CONTENT,
    Q3_PLAN_CONTENT,
    LocalQwenServer,
)
from scripts.acceptance_04d3.policy import REAL_QWEN_MAX_OUTPUT_TOKENS
from scripts.acceptance_04d3.run_real import (
    GateError,
    _all_completed,
    _open_ledger,
    _parse_scenarios,
    _validate_api_key,
    _validate_paths,
    _validate_ports,
    _write_evidence,
    main,
)
from tests.acceptance_04d3.support import make_policy


def test_api_key_hygiene_rejects_paste_artifacts() -> None:
    assert _validate_api_key("  synthetic-key  ") == "synthetic-key"
    with pytest.raises(GateError, match="empty"):
        _validate_api_key("   ")
    with pytest.raises(GateError, match="non-ASCII"):
        _validate_api_key("sk-​key")
    with pytest.raises(GateError, match="whitespace"):
        _validate_api_key("sk-key extra")
    with pytest.raises(GateError, match="quotes"):
        _validate_api_key('"sk-key"')


def test_scenario_parser_rejects_q6_and_duplicates() -> None:
    assert _parse_scenarios("Q1, q2 Q3") == ["Q1", "Q2", "Q3"]
    with pytest.raises(GateError, match="Q6"):
        _parse_scenarios("Q1,Q6")
    with pytest.raises(GateError, match="duplicate"):
        _parse_scenarios("Q1,Q1")
    with pytest.raises(GateError, match="not independently executable"):
        _parse_scenarios("Q7")


def test_paths_reject_relative_and_repo_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(GateError, match="absolute"):
        _validate_paths("d3w-test", "run-01", Path("ledger.sqlite"))
    with pytest.raises(GateError, match="outside the repository"):
        _validate_paths(
            "d3w-test",
            "run-01",
            Path(__file__).resolve().parents[2] / "ledger.sqlite",
        )
    link = tmp_path / "link.sqlite"
    link.write_text("", encoding="utf-8")
    monkeypatch.setattr(Path, "is_symlink", lambda _self: True)
    with pytest.raises(GateError, match="symlink"):
        _validate_paths("d3w-test", "run-01", link)


def test_ports_reject_dev_and_out_of_range() -> None:
    _validate_ports(8102, 5275)
    with pytest.raises(GateError, match="dev/E2E"):
        _validate_ports(5173, 5275)
    with pytest.raises(GateError, match="8102"):
        _validate_ports(8200, 5275)


def test_open_ledger_requires_existing_unless_initialized(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite"
    with pytest.raises(GateError, match="ledger open failed"):
        _open_ledger(path, "d3w-test", initialize=False)
    ledger = _open_ledger(path, "d3w-test", initialize=True)
    try:
        assert ledger.policy.token_policy == ESTIMATED_AUTHORIZED
    finally:
        ledger.close()


def test_open_ledger_resume_requires_explicit_confirmation(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite"
    ledger = _open_ledger(path, "d3w-test", initialize=True)
    try:
        reservation = ledger.reserve(
            task_id="task-1",
            run_id="run-1",
            purpose="provider_http_attempt",
            request_fingerprint="f" * 64,
            input_reserve=60,
            output_reserve=40,
        )
        ledger.mark_sent(reservation.attempt_id)
        ledger.fail(reservation.attempt_id, error_class="ProviderAuthError")
        ledger.stop("provider_terminal_failure:provider_authentication_error")
    finally:
        ledger.close()
    with pytest.raises(GateError, match="identity"):
        _open_ledger(
            path,
            "d3w-test",
            initialize=False,
            resume_stopped=True,
            confirm_resume="wrong",
            resume_reason="retry",
        )
    resumed = _open_ledger(
        path,
        "d3w-test",
        initialize=False,
        resume_stopped=True,
        confirm_resume="d3w-test",
        resume_reason="operator approved retry",
    )
    try:
        assert resumed.metrics().batch_status == "open"
        assert resumed.metrics().reserved_attempts == 1
        assert resumed.metrics().batch_remaining_attempts == 29
    finally:
        resumed.close()


def test_main_blocks_missing_ledger_before_prompt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--run-id", "run-01", "--ledger", str(tmp_path / "missing.sqlite")])
    assert code == 1
    captured = capsys.readouterr()
    assert "ACCEPTANCE_STOPPED" in captured.err


def test_main_blocks_existing_evidence_before_prompt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger_path = tmp_path / "ledger.sqlite"
    ledger = _open_ledger(ledger_path, "d3w-test", initialize=True)
    ledger.close()
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    (evidence_dir / "run-01.json").write_text("{}", encoding="utf-8")
    code = main(
        [
            "--batch-id",
            "d3w-test",
            "--run-id",
            "run-01",
            "--ledger",
            str(ledger_path),
        ]
    )
    assert code == 1
    assert "evidence already exists" in capsys.readouterr().err


def test_completion_requires_q6_pass() -> None:
    results = [
        {"scenario_id": "Q1", "status": "completed", "acceptance": {"verdict": "PASS"}},
        {"scenario_id": "Q2", "status": "completed", "acceptance": {"verdict": "PASS"}},
        {"scenario_id": "Q3", "status": "completed", "acceptance": {"verdict": "PASS"}},
    ]
    assert not _all_completed(results, ["Q1", "Q2", "Q3"])
    results.append({"scenario_id": "Q6", "status": "PASS"})
    assert _all_completed(results, ["Q1", "Q2", "Q3"])


def test_evidence_written_utf8_without_secret(tmp_path: Path) -> None:
    path = tmp_path / "evidence.json"
    _write_evidence(path, {"batch_id": "d3w-test", "summary": "测试"})
    text = path.read_text(encoding="utf-8")
    assert "d3w-test" in text
    assert "测试" in text
    assert "TF_D3_QWEN_API_KEY" not in text


def test_ledger_policy_fixture_is_estimated(tmp_path: Path) -> None:
    path = tmp_path / "fixture.sqlite"
    ledger = AcceptanceLedger.initialize(
        path,
        make_policy("d3w-test", token_policy=ESTIMATED_AUTHORIZED, authorized=True),
    )
    ledger.close()
    assert path.exists()


def _free_port(start: int, stop: int) -> int:
    for port in range(start, stop):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return port
    pytest.skip("no free acceptance port in range")


def test_main_local_end_to_end_uses_hidden_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    server = LocalQwenServer(host="127.0.0.2")
    base_url = server.start()
    run_id = f"runreal-{uuid.uuid4().hex[:8]}"
    backend_port = _free_port(8190, 8200)
    web_port = _free_port(5275, 5350)
    monkeypatch.setattr(run_real, "PROVIDER_URL", base_url + "/chat/completions")
    monkeypatch.setattr(run_real.getpass, "getpass", lambda _prompt: "synthetic-hidden-input-key")
    monkeypatch.setattr("builtins.input", lambda: "")
    try:
        code = run_real.main(
            [
                "--run-id",
                run_id,
                "--ledger",
                str(tmp_path / "ledger.sqlite"),
                "--init-ledger",
                "--scenarios",
                "Q1",
                "--backend-port",
                str(backend_port),
                "--web-port",
                str(web_port),
                "--start-frontend",
                "--manual-review",
            ]
        )
    finally:
        server.stop()
    assert code == 0
    captured = capsys.readouterr()
    assert f'"qwen_max_output_tokens": {REAL_QWEN_MAX_OUTPUT_TOKENS}' in captured.out
    assert '"qwen_timeout_seconds": 60.0' in captured.out
    assert '"qwen_max_retries": 0' in captured.out
    evidence_path = tmp_path / "evidence" / f"{run_id}.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["qwen_max_output_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS
    assert evidence["qwen_timeout_seconds"] == 60.0
    assert evidence["qwen_max_retries"] == 0
    diagnostics = evidence["provider_diagnostics"]
    assert len(diagnostics) == 2
    assert all(item["max_output_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS for item in diagnostics)
    assert all(item["finish_reason"] == "stop" for item in diagnostics)
    assert all(item["task_id"] for item in diagnostics)
    assert all(item["run_id"] for item in diagnostics)
    assert evidence["scenarios"][0]["status"] == "completed"
    assert evidence["scenarios"][0]["acceptance"]["verdict"] == "PASS"
    assert evidence["scenarios"][-1]["scenario_id"] == "Q6"
    assert evidence["scenarios"][-1]["status"] == "PASS"
    assert evidence["scenarios"][-1]["acceptance"]["verdict"] == "PASS"
    attempts = evidence["attempts"]
    assert len(attempts) == 2
    assert all(item["status"] == "confirmed" for item in attempts)
    assert all(item["output_reserve"] == REAL_QWEN_MAX_OUTPUT_TOKENS for item in attempts)
    assert all(item["transport_error_class"] is None for item in attempts)
    assert all(item["provider_error_class"] is None for item in attempts)
    assert all(item["timeout_phase"] is None for item in attempts)
    assert all(item["elapsed_ms"] is not None and item["elapsed_ms"] >= 0 for item in attempts)
    assert {item["attempt_id"] for item in attempts} == {item["attempt_id"] for item in diagnostics}
    database = evidence["scenarios"][0]["database"]
    assert database["plans"]
    assert database["plans"][0]["plan_version"] >= 1
    assert database["steps"]
    assert database["tool_calls"][0]["tool_name"] == "calculator"
    assert database["tool_results"][0]["outcome"] == "succeeded"
    assert database["task"]["final_answer"] is not None
    assert database["run"]["token_usage"]["total_tokens"] > 0
    assert database["messages"]
    assert server.request_count == 2
    assert all(item["max_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS for item in server.requests)
    with sqlite3.connect(
        f"file:{(tmp_path / 'ledger.sqlite').as_posix()}?mode=ro", uri=True
    ) as con:
        attempts = list(con.execute("SELECT attempt_id, output_reserve FROM attempts"))
    assert [row[1] for row in attempts] == [
        REAL_QWEN_MAX_OUTPUT_TOKENS,
        REAL_QWEN_MAX_OUTPUT_TOKENS,
    ]
    assert {item["attempt_id"] for item in diagnostics} == {row[0] for row in attempts}
    assert server.authorizations == ["Bearer synthetic-hidden-input-key"] * 2
    text = evidence_path.read_text(encoding="utf-8")
    assert "TF_D3_QWEN_API_KEY" not in text
    assert "Authorization" not in text
    assert "sk-" not in text


def test_main_truncated_q2_exports_diagnostics_and_skips_q3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = LocalQwenServer(
        host="127.0.0.2",
        plan_content='{"steps": [',
        planner_finish_reason="length",
    )
    base_url = server.start()
    run_id = f"runreal-trunc-{uuid.uuid4().hex[:8]}"
    backend_port = _free_port(8190, 8200)
    web_port = _free_port(5275, 5350)
    monkeypatch.setattr(run_real, "PROVIDER_URL", base_url + "/chat/completions")
    monkeypatch.setattr(run_real.getpass, "getpass", lambda _prompt: "synthetic-hidden-input-key")
    ledger_path = tmp_path / "ledger.sqlite"
    try:
        code = run_real.main(
            [
                "--run-id",
                run_id,
                "--ledger",
                str(ledger_path),
                "--init-ledger",
                "--scenarios",
                "Q2,Q3",
                "--backend-port",
                str(backend_port),
                "--web-port",
                str(web_port),
            ]
        )
    finally:
        server.stop()
    assert code == 1
    evidence = json.loads((tmp_path / "evidence" / f"{run_id}.json").read_text(encoding="utf-8"))
    assert [item["scenario_id"] for item in evidence["scenarios"]] == ["Q2"]
    q2 = evidence["scenarios"][0]
    assert q2["status"] == "failed"
    assert q2["final_answer"] is None
    assert q2["database"]["task"]["failure_reason"] == "planning_failed:invalid_plan_json"
    assert q2["acceptance"]["verdict"] == "FAIL"
    diagnostics = evidence["provider_diagnostics"]
    assert len(diagnostics) == 1
    assert diagnostics[0]["finish_reason"] == "length"
    assert diagnostics[0]["classification"] == "OUTPUT_TRUNCATED_REPORTED"
    assert diagnostics[0]["max_output_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS
    assert diagnostics[0]["content_length"] is not None
    assert diagnostics[0]["content_sha256"] is not None
    assert server.request_count == 1
    with sqlite3.connect(f"file:{ledger_path.as_posix()}?mode=ro", uri=True) as con:
        attempts = list(con.execute("SELECT status, http_status FROM attempts"))
    assert attempts == [("confirmed", 200)]


def test_main_q2_q3_valid_local_plans_pass_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = LocalQwenServer(
        host="127.0.0.2",
        scenario_plans={
            "24+18": Q2_PLAN_CONTENT,
            "365×24": Q3_PLAN_CONTENT,
        },
    )
    base_url = server.start()
    run_id = f"runreal-q23-{uuid.uuid4().hex[:8]}"
    backend_port = _free_port(8190, 8200)
    web_port = _free_port(5275, 5350)
    monkeypatch.setattr(run_real, "PROVIDER_URL", base_url + "/chat/completions")
    monkeypatch.setattr(run_real.getpass, "getpass", lambda _prompt: "synthetic-hidden-input-key")
    ledger_path = tmp_path / "ledger.sqlite"
    try:
        code = run_real.main(
            [
                "--run-id",
                run_id,
                "--ledger",
                str(ledger_path),
                "--init-ledger",
                "--scenarios",
                "Q2,Q3",
                "--backend-port",
                str(backend_port),
                "--web-port",
                str(web_port),
            ]
        )
    finally:
        server.stop()
    assert code == 0
    evidence = json.loads((tmp_path / "evidence" / f"{run_id}.json").read_text(encoding="utf-8"))
    scenarios = {item["scenario_id"]: item for item in evidence["scenarios"]}
    assert set(scenarios) == {"Q2", "Q3"}
    assert scenarios["Q2"]["acceptance"]["verdict"] == "PASS"
    assert scenarios["Q3"]["acceptance"]["verdict"] == "PASS"
    assert scenarios["Q3"]["task"]["id"] != scenarios["Q2"]["task"]["id"]
    assert server.request_count == 4
    assert all(item["max_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS for item in server.requests)
    diagnostics = evidence["provider_diagnostics"]
    assert len(diagnostics) == 4
    assert [item["stage"] for item in diagnostics] == [
        "planner",
        "semantic_verifier",
        "planner",
        "semantic_verifier",
    ]
    assert all(item["finish_reason"] == "stop" for item in diagnostics)
    with sqlite3.connect(f"file:{ledger_path.as_posix()}?mode=ro", uri=True) as con:
        attempts = list(con.execute("SELECT status, http_status FROM attempts"))
    assert attempts == [("confirmed", 200)] * 4


def test_main_invalid_json_with_stop_still_rejects_and_skips_q3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = LocalQwenServer(host="127.0.0.2", plan_content="not json")
    base_url = server.start()
    run_id = f"runreal-badjson-{uuid.uuid4().hex[:8]}"
    backend_port = _free_port(8190, 8200)
    web_port = _free_port(5275, 5350)
    monkeypatch.setattr(run_real, "PROVIDER_URL", base_url + "/chat/completions")
    monkeypatch.setattr(run_real.getpass, "getpass", lambda _prompt: "synthetic-hidden-input-key")
    ledger_path = tmp_path / "ledger.sqlite"
    try:
        code = run_real.main(
            [
                "--run-id",
                run_id,
                "--ledger",
                str(ledger_path),
                "--init-ledger",
                "--scenarios",
                "Q2,Q3",
                "--backend-port",
                str(backend_port),
                "--web-port",
                str(web_port),
            ]
        )
    finally:
        server.stop()
    assert code == 1
    evidence = json.loads((tmp_path / "evidence" / f"{run_id}.json").read_text(encoding="utf-8"))
    assert [item["scenario_id"] for item in evidence["scenarios"]] == ["Q2"]
    q2 = evidence["scenarios"][0]
    assert q2["status"] == "failed"
    assert q2["database"]["task"]["failure_reason"] == "planning_failed:invalid_plan_json"
    diagnostics = evidence["provider_diagnostics"]
    assert len(diagnostics) == 1
    assert diagnostics[0]["finish_reason"] == "stop"
    assert diagnostics[0]["classification"] == "OUTPUT_STOP_REPORTED"
    assert server.request_count == 1


def test_main_markdown_fenced_plan_is_rejected_by_strict_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fenced but otherwise valid plan must not be auto-unwrapped."""
    server = LocalQwenServer(
        host="127.0.0.2",
        plan_content="```json\n" + PLAN_CONTENT + "\n```",
    )
    base_url = server.start()
    run_id = f"runreal-fence-{uuid.uuid4().hex[:8]}"
    backend_port = _free_port(8190, 8200)
    web_port = _free_port(5275, 5350)
    monkeypatch.setattr(run_real, "PROVIDER_URL", base_url + "/chat/completions")
    monkeypatch.setattr(run_real.getpass, "getpass", lambda _prompt: "synthetic-hidden-input-key")
    ledger_path = tmp_path / "ledger.sqlite"
    try:
        code = run_real.main(
            [
                "--run-id",
                run_id,
                "--ledger",
                str(ledger_path),
                "--init-ledger",
                "--scenarios",
                "Q2,Q3",
                "--backend-port",
                str(backend_port),
                "--web-port",
                str(web_port),
            ]
        )
    finally:
        server.stop()
    assert code == 1
    evidence = json.loads((tmp_path / "evidence" / f"{run_id}.json").read_text(encoding="utf-8"))
    assert [item["scenario_id"] for item in evidence["scenarios"]] == ["Q2"]
    q2 = evidence["scenarios"][0]
    assert q2["status"] == "failed"
    assert q2["final_answer"] is None
    assert q2["database"]["task"]["failure_reason"] == "planning_failed:invalid_plan_json"
    assert q2["database"]["steps"] == []
    assert q2["database"]["tool_calls"] == []
    assert q2["database"]["tool_results"] == []
    assert q2["acceptance"]["verdict"] == "FAIL"
    diagnostics = evidence["provider_diagnostics"]
    assert len(diagnostics) == 1
    assert diagnostics[0]["finish_reason"] == "stop"
    assert diagnostics[0]["classification"] == "OUTPUT_STOP_REPORTED"
    assert diagnostics[0]["content_sha256"] is not None
    assert server.request_count == 1


def test_main_manual_review_abnormal_exit_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = LocalQwenServer(host="127.0.0.2")
    base_url = server.start()
    run_id = f"runreal-{uuid.uuid4().hex[:8]}"
    backend_port = _free_port(8150, 8200)
    web_port = _free_port(5275, 5350)
    monkeypatch.setattr(run_real, "PROVIDER_URL", base_url + "/chat/completions")
    monkeypatch.setattr(run_real.getpass, "getpass", lambda _prompt: "synthetic-hidden-input-key")

    def interrupted() -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupted)
    try:
        code = run_real.main(
            [
                "--run-id",
                run_id,
                "--ledger",
                str(tmp_path / "ledger.sqlite"),
                "--init-ledger",
                "--scenarios",
                "Q1",
                "--backend-port",
                str(backend_port),
                "--web-port",
                str(web_port),
                "--start-frontend",
                "--manual-review",
            ]
        )
    finally:
        server.stop()
    assert code == 0
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        assert probe.connect_ex(("127.0.0.1", backend_port)) != 0
    assert (tmp_path / "evidence" / f"{run_id}.json").exists()
