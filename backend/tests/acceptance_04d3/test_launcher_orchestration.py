"""P-FR-01: launcher orchestration with real PostgreSQL/Checkpoint/local HTTP."""

from __future__ import annotations

import asyncio
import socket
import uuid
from pathlib import Path

import pytest
from scripts.acceptance_04d3.isolation import (
    SYNTHETIC_KEY,
    resolve_provider_key,
    run_smoke_scenario,
    start_isolated_services,
)
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.local_qwen import LocalQwenServer
from scripts.acceptance_04d3.policy import ESTIMATED_AUTHORIZED, AcceptanceLedgerError
from tests.acceptance_04d3.support import make_policy


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
        assert services.ledger.metrics().reserved_attempts == 2
        assert services.ledger.metrics().usage_confirmed_attempts == 2
        data_dir = services.data_dir
        manifest = services.manifest_path
        assert data_dir.exists()
        assert manifest is not None and manifest.exists()
        services.stop()
        services = None
        assert not data_dir.exists()
        assert not manifest.exists()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            assert sock.connect_ex(("127.0.0.1", backend_port)) != 0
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
