"""T18-T20, launcher gates, resources and estimator checks."""

from __future__ import annotations

from pathlib import Path

import pytest
from scripts.acceptance_04d3.estimator import estimate_request
from scripts.acceptance_04d3.launcher import (
    ALLOWED_BASE_URL,
    ALLOWED_CHAT_PATH,
    ALLOWED_MODEL,
    ALLOWED_PROTOCOL,
    AcceptanceEnvironment,
    RealExecutionBlocked,
    require_real_mode,
    validate_environment,
)
from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.policy import (
    ESTIMATED_AUTHORIZED,
    STRICT_UNPROVEN,
    AcceptanceBudgetRejected,
)
from scripts.acceptance_04d3.resources import (
    cleanup_owned_data_dir,
    owned_data_dir,
    screenshot_dir,
    validate_run_id,
)
from tests.acceptance_04d3.support import make_policy, request_payload


def _environment(tmp_path: Path, **overrides: object) -> AcceptanceEnvironment:
    values: dict[str, object] = {
        "batch_id": "batch-live-01",
        "database_url": "postgresql+asyncpg://u:p@127.0.0.1:5432/tf_e2e_abc",
        "redis_url": "redis://127.0.0.1:6399/0",
        "backend_port": 8102,
        "web_port": 5275,
        "model": ALLOWED_MODEL,
        "base_url": ALLOWED_BASE_URL,
        "chat_path": ALLOWED_CHAT_PATH,
        "protocol": ALLOWED_PROTOCOL,
        "token_policy": STRICT_UNPROVEN,
        "token_policy_authorized": False,
        "real_execution_authorized": False,
        "api_key_configured": False,
        "ledger_path": None,
        "run_id": "run-1",
    }
    values.update(overrides)
    return AcceptanceEnvironment(**values)  # type: ignore[arg-type]


def test_t19_dry_run_environment_and_gate_rejections(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    assert validate_environment(env, real_mode=False) == []

    assert "real execution is not authorized" in validate_environment(env, real_mode=True)
    assert "STRICT_UNPROVEN forbids real execution" in validate_environment(env, real_mode=True)

    bad_ports = _environment(tmp_path, backend_port=8000)
    assert any("ports" in item for item in validate_environment(bad_ports, real_mode=False))
    bad_db = _environment(tmp_path, database_url="postgresql+asyncpg://u:p@host/taskforge")
    assert any("isolated" in item for item in validate_environment(bad_db, real_mode=False))
    bad_model = _environment(tmp_path, model="other-model")
    assert any("model" in item for item in validate_environment(bad_model, real_mode=False))
    bad_url = _environment(tmp_path, base_url="https://example.invalid/v1")
    assert any("base_url" in item for item in validate_environment(bad_url, real_mode=False))
    unauthorized_estimate = _environment(
        tmp_path, token_policy=ESTIMATED_AUTHORIZED, token_policy_authorized=False
    )
    assert any(
        "not authorized" in item
        for item in validate_environment(unauthorized_estimate, real_mode=False)
    )


def test_strict_and_unresolved_ledgers_block_real_mode(tmp_path: Path) -> None:
    strict_path = tmp_path / "strict.sqlite"
    strict = AcceptanceLedger.initialize(strict_path, make_policy(batch_id="batch-live-01"))
    try:
        with pytest.raises(AcceptanceBudgetRejected, match="STRICT"):
            strict.assert_real_execution_allowed()
    finally:
        strict.close()

    authorized_path = tmp_path / "authorized.sqlite"
    authorized = AcceptanceLedger.initialize(
        authorized_path,
        make_policy(
            batch_id="batch-live-01",
            token_policy=ESTIMATED_AUTHORIZED,
            authorized=True,
        ),
    )
    authorized.reserve(
        task_id="task-1",
        run_id="run-1",
        purpose="planner",
        request_fingerprint="f" * 64,
        input_reserve=10,
        output_reserve=10,
    )
    env = _environment(
        tmp_path,
        token_policy=ESTIMATED_AUTHORIZED,
        token_policy_authorized=True,
        real_execution_authorized=True,
        api_key_configured=True,
        ledger_path=authorized_path,
    )
    try:
        with pytest.raises(RealExecutionBlocked, match="unresolved"):
            require_real_mode(env)
    finally:
        authorized.close()


def test_estimator_covers_complete_request_and_is_labelled(tmp_path: Path) -> None:
    basic = estimate_request(request_payload(), max_output_tokens=512)
    with_tools = estimate_request(
        request_payload().model_copy(
            update={
                "tools": [
                    *request_payload().tools,
                    *request_payload().tools,
                ]
            }
        ),
        max_output_tokens=512,
    )
    assert basic.algorithm == "utf8_bytes_div_3_safety_factor_v1"
    assert "Tokenizer" in basic.limitations
    assert basic.output_reserve == 512
    assert basic.safety_factor == 1.25
    assert with_tools.input_tokens >= basic.input_tokens
    assert basic.total_reserve == basic.input_tokens + 512


def test_t20_resource_ownership_and_screenshot_guard(tmp_path: Path) -> None:
    run_id = "run-2026-11-30"
    assert validate_run_id(run_id) == run_id
    with pytest.raises(ValueError):
        validate_run_id("../escape")

    owned = tmp_path / f"tf_e2e_pg_{run_id}_abc"
    owned.mkdir()
    assert owned_data_dir(run_id, owned, tmp_root=tmp_path) == owned.resolve()

    outside = tmp_path / "other" / f"tf_e2e_pg_{run_id}_x"
    outside.mkdir(parents=True)
    with pytest.raises(ValueError, match="直接位于"):
        owned_data_dir(run_id, outside, tmp_root=tmp_path)

    repo = tmp_path / "repo"
    allowed = repo / "docs/screenshots/04-d/04-d-3"
    allowed.mkdir(parents=True)
    assert screenshot_dir(Path("docs/screenshots/04-d/04-d-3"), repo_root=repo) == allowed.resolve()
    for forbidden in (
        "docs/screenshots/04-c-3/foo.png",
        "docs/screenshots/04-d/04-d-1/foo.png",
        "docs/screenshots/04-d/04-d-2/foo.png",
    ):
        with pytest.raises(ValueError):
            screenshot_dir(Path(forbidden), repo_root=repo)

    cleanup_owned_data_dir(run_id, owned, tmp_root=tmp_path)
    assert not owned.exists()
