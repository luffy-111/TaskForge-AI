"""Isolated acceptance launcher gates.

This module deliberately implements only dry-run preparation in 04-D-3-P. Real
execution remains fail-closed behind an explicit authorization flag and the
Token policy decision. It never reads ``backend/.env``.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from scripts.acceptance_04d3.ledger import AcceptanceLedger
from scripts.acceptance_04d3.policy import (
    ESTIMATED_AUTHORIZED,
    STRICT_UNPROVEN,
    AcceptanceBudgetRejected,
    AcceptanceLedgerError,
)
from scripts.acceptance_04d3.scenarios import planned_totals

ALLOWED_MODEL = "qwen3.7-plus"
ALLOWED_BASE_URL = "https://maas.qianwenaiapi.com/compatible-mode/v1"
ALLOWED_CHAT_PATH = "/chat/completions"
ALLOWED_PROTOCOL = "openai_compatible"
DEFAULT_BACKEND_PORT = 8102
DEFAULT_WEB_PORT = 5275
DEFAULT_TOKEN_POLICY = ESTIMATED_AUTHORIZED
DEFAULT_TOKEN_POLICY_AUTHORIZED = True
FORBIDDEN_PORTS = {8000, 5173, 8100, 8101, 5273, 5274}
REAL_EXECUTION_AUTHORIZED = False


class RealExecutionBlocked(RuntimeError):
    """Real execution is not authorized or a required gate is missing."""


@dataclass(frozen=True)
class AcceptanceEnvironment:
    batch_id: str
    database_url: str
    redis_url: str
    backend_port: int
    web_port: int
    model: str
    base_url: str
    chat_path: str
    protocol: str
    token_policy: str
    token_policy_authorized: bool
    real_execution_authorized: bool
    api_key_configured: bool
    ledger_path: Path | None = None
    run_id: str = ""

    def public_dict(self) -> dict[str, object]:
        data = asdict(self)
        data.pop("api_key_configured", None)
        data["ledger_path"] = str(self.ledger_path) if self.ledger_path else None
        return data


def validate_environment(env: AcceptanceEnvironment, *, real_mode: bool) -> list[str]:
    errors: list[str] = []
    if not env.batch_id or len(env.batch_id) > 80:
        errors.append("acceptance_batch_id missing or too long")
    if env.backend_port in FORBIDDEN_PORTS or env.web_port in FORBIDDEN_PORTS:
        errors.append("acceptance ports must not reuse dev/E2E ports 8000/5173/8100/8101")
    if env.backend_port == env.web_port:
        errors.append("backend and web ports must differ")
    if env.backend_port != DEFAULT_BACKEND_PORT and env.backend_port not in range(8102, 8200):
        errors.append("backend port outside isolated acceptance range")
    if env.web_port != DEFAULT_WEB_PORT and env.web_port not in range(5275, 5375):
        errors.append("web port outside isolated acceptance range")
    if not env.database_url.startswith("postgresql+asyncpg://"):
        errors.append("database_url must use postgresql+asyncpg")
    database_name = env.database_url.rsplit("/", 1)[-1].split("?", 1)[0]
    if not database_name.startswith(("tf_e2e_", "tf_d3_")):
        errors.append("acceptance database must be an isolated tf_e2e_/tf_d3_ database")
    if env.model != ALLOWED_MODEL:
        errors.append("model is not the authorized qwen3.7-plus")
    if env.base_url != ALLOWED_BASE_URL:
        errors.append("base_url is not the authorized Qwen endpoint")
    if env.chat_path != ALLOWED_CHAT_PATH:
        errors.append("chat_path is not the authorized Qwen path")
    if env.protocol != ALLOWED_PROTOCOL:
        errors.append("protocol is not openai_compatible")
    if env.token_policy not in {STRICT_UNPROVEN, ESTIMATED_AUTHORIZED}:
        errors.append("unknown token policy")
    if env.token_policy == ESTIMATED_AUTHORIZED and not env.token_policy_authorized:
        errors.append("estimated token policy is not authorized")
    if real_mode:
        if not env.real_execution_authorized:
            errors.append("real execution is not authorized")
        if env.token_policy == STRICT_UNPROVEN:
            errors.append("STRICT_UNPROVEN forbids real execution")
        if not env.api_key_configured:
            errors.append("acceptance API key is not configured")
        if env.ledger_path is None:
            errors.append("acceptance ledger path is required")
    return errors


def open_ledger(env: AcceptanceEnvironment) -> AcceptanceLedger:
    if env.ledger_path is None:
        raise AcceptanceLedgerError("acceptance ledger path is missing")
    return AcceptanceLedger.open_existing(env.ledger_path, env.batch_id)


def require_real_mode(env: AcceptanceEnvironment) -> AcceptanceLedger:
    errors = validate_environment(env, real_mode=True)
    if errors:
        raise RealExecutionBlocked("; ".join(errors))
    ledger = open_ledger(env)
    try:
        ledger.assert_real_execution_allowed()
    except AcceptanceBudgetRejected as exc:
        raise RealExecutionBlocked(str(exc)) from exc
    return ledger


def build_from_env() -> AcceptanceEnvironment:
    """Build a dry-run environment without reading backend/.env."""
    return AcceptanceEnvironment(
        batch_id=os.environ.get("TF_D3_BATCH_ID", ""),
        database_url=os.environ.get("TF_D3_DATABASE_URL", ""),
        redis_url=os.environ.get("TF_D3_REDIS_URL", ""),
        backend_port=int(os.environ.get("TF_D3_BACKEND_PORT", str(DEFAULT_BACKEND_PORT))),
        web_port=int(os.environ.get("TF_D3_WEB_PORT", str(DEFAULT_WEB_PORT))),
        model=os.environ.get("TF_D3_QWEN_MODEL", ""),
        base_url=os.environ.get("TF_D3_QWEN_BASE_URL", ""),
        chat_path=os.environ.get("TF_D3_QWEN_CHAT_PATH", ""),
        protocol=os.environ.get("TF_D3_QWEN_API_PROTOCOL", ""),
        token_policy=os.environ.get("TF_D3_TOKEN_POLICY", DEFAULT_TOKEN_POLICY),
        token_policy_authorized=(
            os.environ.get("TF_D3_TOKEN_POLICY_AUTHORIZED", "true").lower() == "true"
        ),
        real_execution_authorized=os.environ.get("TF_D3_REAL_EXECUTION_AUTHORIZED") == "true",
        api_key_configured=bool(os.environ.get("TF_D3_QWEN_API_KEY")),
        ledger_path=(
            Path(os.environ["TF_D3_LEDGER_PATH"]) if "TF_D3_LEDGER_PATH" in os.environ else None
        ),
        run_id=os.environ.get("E2E_RUN_ID", ""),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="04-D-3 acceptance launcher (dry-run)")
    parser.add_argument("--dry-run", action="store_true", default=True)
    parser.add_argument("--real", action="store_true")
    args = parser.parse_args(argv)
    env = build_from_env()
    errors = validate_environment(env, real_mode=args.real)
    planned_attempts, planned_tokens = planned_totals()
    output = {
        "mode": "real" if args.real else "dry-run",
        "environment": env.public_dict(),
        "errors": errors,
        "planned_http_attempts": planned_attempts,
        "planned_token_estimate": planned_tokens,
        "real_execution_authorized": False,
        "token_hard_cap_proven": False,
        "compiled_real_execution_authorized": REAL_EXECUTION_AUTHORIZED,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    if args.real:
        print("REAL_EXECUTION_NOT_AUTHORIZED: 04-D-3-P does not execute real Qwen")
        return 2
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())
