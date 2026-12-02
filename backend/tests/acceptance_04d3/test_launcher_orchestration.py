"""P-FR-01: launcher orchestration with real PostgreSQL/Checkpoint/local HTTP."""

from __future__ import annotations

import asyncio
import json
import socket
import sqlite3
import uuid
from pathlib import Path

import pgserver
import pytest
from scripts.acceptance_04d3.isolation import (
    REAL_QWEN_TIMEOUT_SECONDS,
    SYNTHETIC_KEY,
    resolve_provider_key,
    run_scenario_plan,
    run_smoke_scenario,
    start_isolated_services,
)
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.local_qwen import LocalQwenServer
from scripts.acceptance_04d3.policy import (
    ESTIMATED_AUTHORIZED,
    REAL_QWEN_MAX_OUTPUT_TOKENS,
    AcceptanceLedgerError,
)
from tests.acceptance_04d3.support import make_policy

from app.core.config import Settings


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_real_output_cap_matches_production_default() -> None:
    default = Settings.model_fields["qwen_max_output_tokens"].default
    assert default == REAL_QWEN_MAX_OUTPUT_TOKENS


def test_pfr01_real_endpoint_requires_secure_env_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TF_D3_QWEN_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="TF_D3_QWEN_API_KEY"):
        resolve_provider_key("https://example.com/chat/completions", True)
    with pytest.raises(RuntimeError, match="real authorization"):
        resolve_provider_key("https://example.com/chat/completions", False)
    monkeypatch.setenv("TF_D3_QWEN_API_KEY", "synthetic-key-for-test-only")
    assert (
        resolve_provider_key("https://example.com/chat/completions", True)
        == "synthetic-key-for-test-only"
    )


def test_pfr01_local_endpoint_ignores_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TF_D3_QWEN_API_KEY", "must-not-be-used-locally")
    assert resolve_provider_key("http://127.0.0.1:9/chat/completions", False) == SYNTHETIC_KEY


def test_pfr01_retain_on_stop_keeps_owned_data_until_cleanup(tmp_path: Path) -> None:
    run_id = f"pfr01-{uuid.uuid4().hex[:8]}"
    ledger_path = tmp_path / "ledger.sqlite"
    AcceptanceLedger.initialize(
        ledger_path,
        make_policy(
            batch_id="pfr01-batch",
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    ).close()
    server = LocalQwenServer()
    base_url = server.start()
    services = None
    try:
        services = start_isolated_services(
            run_id=run_id,
            batch_id="pfr01-batch",
            provider_base_url=base_url + "/chat/completions",
            backend_port=_free_port(),
            web_port=_free_port(),
            ledger_path=ledger_path,
            manifest_root=tmp_path / "manifests",
            retain_on_stop=True,
        )
        data_dir = services.data_dir
        manifest = services.manifest_path
        services.stop()
        assert data_dir.exists()
        assert manifest is not None and manifest.exists()
        restarted = pgserver.get_server(str(data_dir))
        try:
            assert restarted.psql("SELECT COUNT(*) FROM tasks") is not None
        finally:
            restarted.cleanup()
        services.cleanup_retained()
        assert not data_dir.exists()
        assert not manifest.exists()
        with pytest.raises(RuntimeError, match="no retained"):
            services.cleanup_retained()
        services = None
    finally:
        if services is not None:
            services.stop()
        server.stop()


def test_pfr01_launcher_starts_real_stack_and_cleans_up(tmp_path: Path) -> None:
    run_id = f"pfr01-{uuid.uuid4().hex[:8]}"
    ledger_path = tmp_path / "ledger.sqlite"
    AcceptanceLedger.initialize(
        ledger_path,
        make_policy(
            batch_id="pfr01-batch",
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    )
    server = LocalQwenServer()
    base_url = server.start()
    backend_port = _free_port()
    web_port = _free_port()
    services = None
    try:
        services = start_isolated_services(
            run_id=run_id,
            batch_id="pfr01-batch",
            provider_base_url=base_url + "/chat/completions",
            backend_port=backend_port,
            web_port=web_port,
            ledger_path=ledger_path,
            manifest_root=tmp_path / "manifests",
        )
        result = asyncio.run(run_smoke_scenario(f"http://127.0.0.1:{backend_port}"))
        assert result["status"] == "completed"
        assert result["final_answer"] is not None
        assert "5187" in result["final_answer"]
        assert result["steps"][0]["status"] == "completed"
        assert server.request_count == 2
        assert services.transport.transport_attempts == 2
        assert services.provider_max_output_tokens == REAL_QWEN_MAX_OUTPUT_TOKENS
        assert services.provider_timeout_seconds == REAL_QWEN_TIMEOUT_SECONDS
        assert services.provider_max_retries == 0
        assert all(item["max_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS for item in server.requests)
        diagnostics = services.provider_diagnostics.as_list()
        assert len(diagnostics) == 2
        assert all(item["max_output_tokens"] == REAL_QWEN_MAX_OUTPUT_TOKENS for item in diagnostics)
        assert all(item["finish_reason"] == "stop" for item in diagnostics)
        with sqlite3.connect(f"file:{ledger_path.as_posix()}?mode=ro", uri=True) as con:
            reserves = [row[0] for row in con.execute("SELECT output_reserve FROM attempts")]
        assert reserves == [REAL_QWEN_MAX_OUTPUT_TOKENS, REAL_QWEN_MAX_OUTPUT_TOKENS]
        assert services.ledger.metrics().reserved_attempts == 2
        assert services.ledger.metrics().usage_confirmed_attempts == 2
        data_dir = services.data_dir
        manifest = services.manifest_path
        thread = services.thread
        assert data_dir.exists()
        assert manifest is not None and manifest.exists()
        services.stop()
        services = None
        assert thread is not None and not thread.is_alive()
        assert not data_dir.exists()
        assert not manifest.exists()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            assert sock.connect_ex(("127.0.0.1", backend_port)) != 0
    finally:
        if services is not None:
            services.stop()
        server.stop()


def test_explicit_512_output_cap_is_preserved_for_low_budget_tests(tmp_path: Path) -> None:
    run_id = f"pfr01-{uuid.uuid4().hex[:8]}"
    ledger_path = tmp_path / "ledger.sqlite"
    AcceptanceLedger.initialize(
        ledger_path,
        make_policy(
            batch_id="pfr01-batch",
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    ).close()
    server = LocalQwenServer()
    base_url = server.start()
    services = None
    try:
        services = start_isolated_services(
            run_id=run_id,
            batch_id="pfr01-batch",
            provider_base_url=base_url + "/chat/completions",
            backend_port=_free_port(),
            web_port=_free_port(),
            ledger_path=ledger_path,
            qwen_max_output_tokens=512,
        )
        result = asyncio.run(run_smoke_scenario(f"http://127.0.0.1:{services.backend_port}"))
        assert result["status"] == "completed"
        assert services.provider_max_output_tokens == 512
        assert all(item["max_tokens"] == 512 for item in server.requests)
        diagnostics = services.provider_diagnostics.as_list()
        assert diagnostics and all(item["max_output_tokens"] == 512 for item in diagnostics)
        with sqlite3.connect(f"file:{ledger_path.as_posix()}?mode=ro", uri=True) as con:
            reserves = [row[0] for row in con.execute("SELECT output_reserve FROM attempts")]
        assert reserves and all(value == 512 for value in reserves)
    finally:
        if services is not None:
            services.stop()
        server.stop()


def test_pfr01_launcher_closes_loop_after_401_and_repeated_stop(tmp_path: Path) -> None:
    run_id = f"pfr01-{uuid.uuid4().hex[:8]}"
    ledger_path = tmp_path / "ledger.sqlite"
    AcceptanceLedger.initialize(
        ledger_path,
        make_policy(
            batch_id="pfr01-batch",
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    ).close()
    server = LocalQwenServer(fail_first=1, fail_status=401)
    base_url = server.start()
    services = None
    try:
        services = start_isolated_services(
            run_id=run_id,
            batch_id="pfr01-batch",
            provider_base_url=base_url + "/chat/completions",
            backend_port=_free_port(),
            web_port=_free_port(),
            ledger_path=ledger_path,
            manifest_root=tmp_path / "manifests",
        )
        result = asyncio.run(run_smoke_scenario(f"http://127.0.0.1:{services.backend_port}"))
        assert result["status"] == "failed"
        assert result["final_answer"] is None
        assert server.request_count == 1
        metrics = services.ledger.metrics()
        assert metrics.http_responses_received == 1
        assert metrics.usage_confirmed_attempts == 0
        assert metrics.batch_status == "stopped"
        thread = services.thread
        services.stop()
        services.stop()
        assert thread is not None and not thread.is_alive()
        services = None
    finally:
        if services is not None:
            services.stop()
        server.stop()


def test_pfr01_start_failure_cleans_owned_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = f"pfr01-{uuid.uuid4().hex[:8]}"
    ledger_path = tmp_path / "ledger.sqlite"
    AcceptanceLedger.initialize(
        ledger_path,
        make_policy(
            batch_id="pfr01-batch",
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    ).close()
    owned = tmp_path / f"tf_e2e_pg_{run_id}_fixed"

    def fake_mkdtemp(prefix: str) -> str:
        owned.mkdir()
        return str(owned)

    monkeypatch.setattr("scripts.acceptance_04d3.isolation.tempfile.mkdtemp", fake_mkdtemp)
    with pytest.raises(AcceptanceLedgerError):
        start_isolated_services(
            run_id=run_id,
            batch_id="pfr01-batch",
            provider_base_url="http://127.0.0.1:9/chat/completions",
            backend_port=_free_port(),
            web_port=_free_port(),
            ledger_path=tmp_path / "missing-ledger.sqlite",
        )
    assert not owned.exists()


@pytest.mark.asyncio
async def test_pfr01_refuses_occupied_port(tmp_path: Path) -> None:
    run_id = f"pfr01-{uuid.uuid4().hex[:8]}"
    ledger_path = tmp_path / "ledger.sqlite"
    AcceptanceLedger.initialize(
        ledger_path,
        make_policy(
            batch_id="pfr01-batch",
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    ).close()
    server = LocalQwenServer()
    base_url = server.start()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        port = int(occupied.getsockname()[1])
        try:
            with pytest.raises(RuntimeError, match="in use"):
                start_isolated_services(
                    run_id=run_id,
                    batch_id="pfr01-batch",
                    provider_base_url=base_url + "/chat/completions",
                    backend_port=port,
                    web_port=_free_port(),
                    ledger_path=ledger_path,
                )
        finally:
            server.stop()


def test_invalid_plan_dependency_and_tool_args_are_rejected_without_tool_execution(
    tmp_path: Path,
) -> None:
    """PlanValidator keeps rejecting unknown dependencies and invalid tool args."""
    invalid_plan = json.dumps(
        {
            "steps": [
                {
                    "id": "calculate_first",
                    "name": "计算第一项",
                    "description": "使用 calculator 计算 (24+18)*7",
                    "tool_name": "calculator",
                    "tool_args": {"expression": 123},
                    "depends_on": [],
                    "completion_criteria": ["返回 294"],
                },
                {
                    "id": "summarize",
                    "name": "总结验证",
                    "description": "确认两项结果",
                    "tool_name": None,
                    "tool_args": {},
                    "depends_on": ["missing_step"],
                    "completion_criteria": ["两项结果均正确"],
                },
            ],
            "acceptance_criteria": ["结果分别为 294 与 12"],
        },
        ensure_ascii=False,
    )
    run_id = f"pfr01-invalid-{uuid.uuid4().hex[:8]}"
    ledger_path = tmp_path / "ledger.sqlite"
    AcceptanceLedger.initialize(
        ledger_path,
        make_policy(
            batch_id="pfr01-batch",
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    ).close()
    server = LocalQwenServer(plan_content=invalid_plan)
    base_url = server.start()
    services = None
    try:
        services = start_isolated_services(
            run_id=run_id,
            batch_id="pfr01-batch",
            provider_base_url=base_url + "/chat/completions",
            backend_port=_free_port(),
            web_port=_free_port(),
            ledger_path=ledger_path,
            qwen_max_output_tokens=512,
        )
        results = asyncio.run(
            run_scenario_plan(
                f"http://127.0.0.1:{services.backend_port}",
                ["Q2"],
                with_conversation=False,
                database_url=services.database_url,
            )
        )
        assert len(results) == 1
        result = results[0]
        assert result["status"] == "failed"
        assert result["final_answer"] is None
        failure_reason = result["database"]["task"]["failure_reason"]
        assert "missing_dependency" in failure_reason
        assert "invalid_tool_args" in failure_reason
        assert result["database"]["steps"] == []
        assert result["database"]["tool_calls"] == []
        assert result["database"]["tool_results"] == []
        assert result["acceptance"]["verdict"] == "FAIL"
        # Bounded existing planner retries (max_llm_calls=6); no new retry was added.
        assert server.request_count == 6
        assert all(item["max_tokens"] == 512 for item in server.requests)
        diagnostics = services.provider_diagnostics.as_list()
        assert len(diagnostics) == 6
        assert all(item["stage"] == "planner" for item in diagnostics)
        assert all(item["finish_reason"] == "stop" for item in diagnostics)
        metrics = services.ledger.metrics()
        assert metrics.reserved_attempts == 6
        assert metrics.usage_confirmed_attempts == 6
        assert metrics.batch_status == "open"
    finally:
        if services is not None:
            services.stop()
        server.stop()
