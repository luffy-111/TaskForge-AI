"""Interactive real-Qwen acceptance entry for 04-D-3-W.

The API key is read with getpass, held only in this process environment, and
never written to argv, logs, SQLite, evidence files or child processes. All
gate checks run before the key prompt. Local tests never call this entry with a
real key and never contact Qwen.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import ipaddress
import json
import os
import re
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from scripts.acceptance_04d3 import ESTIMATED_AUTHORIZED, AcceptanceLedger, make_policy
from scripts.acceptance_04d3.evidence import collect_ledger_attempts
from scripts.acceptance_04d3.isolation import (
    REAL_QWEN_MAX_RETRIES,
    REAL_QWEN_TIMEOUT_SECONDS,
    run_scenario_plan,
    start_isolated_services,
)
from scripts.acceptance_04d3.policy import (
    REAL_QWEN_MAX_OUTPUT_TOKENS,
    AcceptanceBudgetRejected,
    AcceptanceLedgerError,
)
from scripts.acceptance_04d3.resources import validate_run_id

PROVIDER_URL = "https://maas.qianwenaiapi.com/compatible-mode/v1/chat/completions"
APPROVED_REAL_LEDGER_PATH = Path(r"D:\TaskForgeAcceptance\04d3\d3w.sqlite")
DEFAULT_BATCH_ID = "d3w-2026-12-01"
DEFAULT_BACKEND_PORT = 8102
DEFAULT_WEB_PORT = 5275
EXECUTABLE_SCENARIOS = ("Q1", "Q2", "Q3", "Q4", "Q5")
CORE_SCENARIOS = ("Q1", "Q2", "Q3")
FORBIDDEN_PORTS = {8000, 5173, 8100, 8101, 5273, 5274}
BATCH_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{3,80}$")
KEY_ENV = "TF_D3_QWEN_API_KEY"
ACCEPTANCE_PASSWORD = "acceptancePass123"


class GateError(RuntimeError):
    """A prerequisite failed; no real request may be sent."""


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _is_local_provider() -> bool:
    host = urlparse(PROVIDER_URL).hostname or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _normalized_path(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _parse_scenarios(raw: str) -> list[str]:
    items = [item.strip().upper() for item in raw.replace(" ", ",").split(",") if item.strip()]
    if not items:
        raise GateError("at least one scenario is required")
    if len(set(items)) != len(items):
        raise GateError("duplicate scenario ids are not allowed")
    for item in items:
        if item not in EXECUTABLE_SCENARIOS:
            raise GateError(f"scenario {item} is not independently executable; Q6 merges into Q1")
    return items


def _validate_paths(
    batch_id: str, run_id: str, ledger_path: Path, *, enforce_real: bool | None = None
) -> Path:
    if not BATCH_ID_PATTERN.fullmatch(batch_id):
        raise GateError("acceptance_batch_id must match [A-Za-z0-9._-]{3,80}")
    validate_run_id(run_id)
    if not ledger_path.is_absolute():
        raise GateError("ledger path must be absolute")
    if ledger_path.is_symlink():
        raise GateError("ledger path must not be a symlink")
    resolved = ledger_path.resolve()
    if _repo_root() in resolved.parents:
        raise GateError("ledger must live outside the repository")
    if not resolved.parent.is_dir():
        raise GateError("ledger parent directory must already exist")
    real_mode = (not _is_local_provider()) if enforce_real is None else enforce_real
    if real_mode and _normalized_path(resolved) != _normalized_path(APPROVED_REAL_LEDGER_PATH):
        raise GateError("real execution must use the approved acceptance ledger path")
    return resolved


def _validate_ports(backend_port: int, web_port: int) -> None:
    if backend_port in FORBIDDEN_PORTS or web_port in FORBIDDEN_PORTS:
        raise GateError("acceptance ports must not reuse dev/E2E ports")
    if backend_port == web_port:
        raise GateError("backend and web ports must differ")
    if backend_port not in range(8102, 8200):
        raise GateError("backend port must be in 8102-8199")
    if web_port not in range(5275, 5375):
        raise GateError("web port must be in 5275-5374")


def _validate_api_key(raw: str) -> str:
    key = raw.strip()
    if not key:
        raise GateError("empty API key; real execution aborted")
    if not key.isascii():
        raise GateError("API key contains non-ASCII characters; paste the raw key")
    if any(character.isspace() for character in key):
        raise GateError("API key contains whitespace; paste the raw key without quotes")
    if len(key) >= 2 and key[0] == key[-1] and key[0] in {'"', "'"}:
        raise GateError("API key is surrounded by quotes; paste the raw key")
    return key


def _open_ledger(
    path: Path,
    batch_id: str,
    *,
    initialize: bool,
    resume_stopped: bool = False,
    confirm_resume: str = "",
    resume_reason: str = "",
    enforce_real: bool = False,
) -> AcceptanceLedger:
    if enforce_real and initialize:
        raise GateError("--init-ledger is forbidden for real acceptance execution")
    policy = make_policy(
        batch_id,
        token_policy=ESTIMATED_AUTHORIZED,
        authorized=True,
    )
    try:
        if initialize:
            if resume_stopped:
                raise GateError("--resume-stopped cannot be combined with --init-ledger")
            ledger = AcceptanceLedger.initialize(path, policy)
        else:
            ledger = AcceptanceLedger.open_existing(path, batch_id)
        if ledger.is_inherited:
            try:
                ledger.verify_inheritance()
            except AcceptanceLedgerError as exc:
                ledger.close()
                raise GateError(f"inheritance verification failed: {exc}") from exc
        elif ledger.policy != policy:
            ledger.close()
            raise GateError("ledger policy differs from the authorized plan C policy")
        if enforce_real and not ledger.is_inherited:
            ledger.close()
            raise GateError("real execution requires an inherited child batch")
        if resume_stopped:
            ledger.resume_stopped(
                confirmed_batch_id=confirm_resume,
                reason=resume_reason,
            )
        ledger.assert_real_execution_allowed()
        metrics = ledger.metrics()
        if metrics.unresolved_attempts:
            ledger.close()
            raise GateError("unresolved attempts exist; real execution is blocked")
        return ledger
    except AcceptanceBudgetRejected as exc:
        raise GateError(f"ledger gate rejected real execution: {exc}") from exc
    except AcceptanceLedgerError as exc:
        raise GateError(f"ledger open failed: {exc}") from exc


def _evidence_path(ledger_path: Path, run_id: str) -> Path:
    directory = ledger_path.parent / "evidence"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{run_id}.json"


def _write_evidence(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _full_evidence(
    results: list[dict[str, Any]],
    metrics: Any,
    *,
    batch_id: str,
    run_id: str,
    error: str | None,
    provider_diagnostics: list[dict[str, Any]] | None = None,
    qwen_max_output_tokens: int = REAL_QWEN_MAX_OUTPUT_TOKENS,
    qwen_timeout_seconds: float = REAL_QWEN_TIMEOUT_SECONDS,
    qwen_max_retries: int = REAL_QWEN_MAX_RETRIES,
    attempts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "batch_id": batch_id,
        "run_id": run_id,
        "captured_at": datetime.now(UTC).isoformat(),
        "qwen_max_output_tokens": qwen_max_output_tokens,
        "qwen_timeout_seconds": qwen_timeout_seconds,
        "qwen_max_retries": qwen_max_retries,
        "scenarios": results,
        "provider_diagnostics": provider_diagnostics or [],
        "attempts": attempts or [],
        "ledger": None if metrics is None else asdict(metrics),
        "error": error,
        "token_hard_cap_proven": False,
        "real_execution_authorized": True,
    }


def _summarise(
    results: list[dict[str, Any]], metrics: Any, *, error: str | None = None
) -> dict[str, Any]:
    return {
        "scenarios": [
            {
                "scenario_id": item.get("scenario_id"),
                "status": item.get("status"),
                "task_id": item.get("task_id"),
                "run_id": (item.get("run") or {}).get("id"),
                "replan_count": (item.get("run") or {}).get("replan_count"),
                "token_usage": (item.get("run") or {}).get("token_usage"),
                "acceptance_verdict": (item.get("acceptance") or {}).get("verdict"),
                "failed_checks": (item.get("acceptance") or {}).get("failed_checks", []),
            }
            for item in results
        ],
        "ledger": asdict(metrics),
        "error": error,
        "token_hard_cap_proven": False,
        "real_execution_authorized": True,
    }


def _all_completed(results: list[dict[str, Any]], requested: list[str]) -> bool:
    by_id = {item["scenario_id"]: item for item in results}
    for scenario_id in requested:
        item = by_id.get(scenario_id)
        if item is None or item.get("status") != "completed":
            return False
        acceptance = item.get("acceptance")
        if not isinstance(acceptance, dict) or acceptance.get("verdict") != "PASS":
            return False
    q6 = by_id.get("Q6")
    if "Q1" in requested and q6 is None:
        return False
    if q6 is not None and q6.get("status") != "PASS":
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="04-D-3-W interactive real-Qwen acceptance")
    parser.add_argument("--batch-id", default=os.environ.get("TF_D3_BATCH_ID", DEFAULT_BATCH_ID))
    parser.add_argument("--run-id", default=os.environ.get("E2E_RUN_ID", ""))
    parser.add_argument("--ledger", default=os.environ.get("TF_D3_LEDGER_PATH", ""))
    parser.add_argument("--scenarios", default=",".join(CORE_SCENARIOS))
    parser.add_argument("--backend-port", type=int, default=DEFAULT_BACKEND_PORT)
    parser.add_argument("--web-port", type=int, default=DEFAULT_WEB_PORT)
    parser.add_argument("--start-frontend", action="store_true")
    parser.add_argument("--init-ledger", action="store_true")
    parser.add_argument("--resume-stopped", action="store_true")
    parser.add_argument("--confirm-resume", default="")
    parser.add_argument("--resume-reason", default="")
    parser.add_argument("--manual-review", action="store_true")
    parser.add_argument("--close-batch", action="store_true")
    args = parser.parse_args(argv)

    ledger: AcceptanceLedger | None = None
    services = None
    results: list[dict[str, Any]] = []
    provider_diagnostics: list[dict[str, Any]] | None = None
    metrics_snapshot: Any = None
    evidence_path: Path | None = None
    ledger_path: Path | None = None
    attempts: list[dict[str, Any]] | None = None
    evidence_written = False
    error: str | None = None
    try:
        if not args.ledger:
            raise GateError("--ledger is required (outside the repository)")
        if args.manual_review and not args.start_frontend:
            raise GateError("--manual-review requires --start-frontend")
        enforce_real = not _is_local_provider()
        if enforce_real and args.init_ledger:
            raise GateError("--init-ledger is forbidden for real acceptance execution")
        scenarios = _parse_scenarios(args.scenarios)
        account_email = f"acceptance-{datetime.now(UTC).strftime('%Y%m%d%H%M%S%f')}@example.com"
        candidate = Path(args.ledger).parent / "evidence" / f"{args.run_id}.json"
        if candidate.exists():
            raise GateError(f"evidence already exists for run {args.run_id}; use a new --run-id")
        ledger_path = _validate_paths(args.batch_id, args.run_id, Path(args.ledger))
        evidence_path = _evidence_path(ledger_path, args.run_id)
        _validate_ports(args.backend_port, args.web_port)
        ledger = _open_ledger(
            ledger_path,
            args.batch_id,
            initialize=args.init_ledger,
            resume_stopped=args.resume_stopped,
            confirm_resume=args.confirm_resume,
            resume_reason=args.resume_reason,
            enforce_real=enforce_real,
        )
        preflight = {
            "batch_id": args.batch_id,
            "run_id": args.run_id,
            "scenarios": scenarios,
            "backend_port": args.backend_port,
            "web_port": args.web_port,
            "start_frontend": args.start_frontend,
            "ledger": str(ledger_path),
            "provider_url": PROVIDER_URL,
            "qwen_max_output_tokens": REAL_QWEN_MAX_OUTPUT_TOKENS,
            "qwen_timeout_seconds": REAL_QWEN_TIMEOUT_SECONDS,
            "qwen_max_retries": REAL_QWEN_MAX_RETRIES,
            "batch_attempt_limit": ledger.policy.batch_attempt_limit,
            "batch_token_limit": ledger.policy.batch_token_limit,
            "task_attempt_limit": ledger.policy.task_attempt_limit,
            "task_token_limit": ledger.policy.task_token_limit,
            "parent_batch_id": ledger.parent_batch_id,
            "token_policy": ESTIMATED_AUTHORIZED,
            "token_hard_cap_proven": False,
        }
        print(json.dumps({"preflight": preflight}, ensure_ascii=True, indent=2), flush=True)

        key = _validate_api_key(getpass.getpass("Qwen API Key (input hidden): "))
        os.environ.pop(KEY_ENV, None)
        os.environ[KEY_ENV] = key
        del key

        services = start_isolated_services(
            run_id=args.run_id,
            batch_id=args.batch_id,
            provider_base_url=PROVIDER_URL,
            backend_port=args.backend_port,
            web_port=args.web_port,
            ledger_path=ledger_path,
            start_frontend=args.start_frontend,
            real_execution_authorized=True,
            qwen_max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
            qwen_timeout_seconds=REAL_QWEN_TIMEOUT_SECONDS,
        )
        results = asyncio.run(
            run_scenario_plan(
                f"http://127.0.0.1:{args.backend_port}",
                scenarios,
                with_conversation=True,
                database_url=services.database_url,
                account_email=account_email,
                account_password=ACCEPTANCE_PASSWORD,
            )
        )
        provider_diagnostics = services.provider_diagnostics.as_list()
        if ledger_path is not None:
            attempts = collect_ledger_attempts(ledger_path, provider_diagnostics)
        if not _all_completed(results, scenarios):
            error = "one or more requested scenarios did not pass acceptance"
        if args.close_batch and error is None:
            ledger.stop("acceptance_complete")
        metrics_snapshot = ledger.metrics()
        full = _full_evidence(
            results,
            metrics_snapshot,
            batch_id=args.batch_id,
            run_id=args.run_id,
            error=error,
            provider_diagnostics=provider_diagnostics,
            qwen_max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
            qwen_timeout_seconds=REAL_QWEN_TIMEOUT_SECONDS,
            qwen_max_retries=REAL_QWEN_MAX_RETRIES,
            attempts=attempts,
        )
        _write_evidence(evidence_path, full)
        evidence_written = True
    except (GateError, AcceptanceLedgerError, AcceptanceBudgetRejected) as exc:
        error = str(exc)
    except KeyboardInterrupt:
        error = "interrupted by operator"
    except EOFError:
        error = "no API key input; real execution aborted"
    finally:
        if ledger is not None and metrics_snapshot is None:
            try:
                metrics_snapshot = ledger.metrics()
            except Exception:  # noqa: BLE001 - preserve the original error
                metrics_snapshot = None
        if services is not None and provider_diagnostics is None:
            provider_diagnostics = services.provider_diagnostics.as_list()
        if args.manual_review and services is not None and error is None:
            manual = {
                "mode": "manual-review",
                "backend": f"http://127.0.0.1:{services.backend_port}",
                "frontend": (
                    f"http://127.0.0.1:{services.web_port}"
                    if services.frontend_process is not None
                    else None
                ),
                "tasks": [
                    {"scenario_id": item.get("scenario_id"), "task_id": item.get("task_id")}
                    for item in results
                ],
                "login": {
                    "email": account_email,
                    "password": ACCEPTANCE_PASSWORD,
                },
                "evidence": str(evidence_path),
            }
            print(json.dumps({"manual_review": manual}, ensure_ascii=True, indent=2), flush=True)
            print("Press Enter after browser acceptance to stop services and clean up.", flush=True)
            try:
                input()
            except (EOFError, KeyboardInterrupt):
                pass
        if services is not None:
            try:
                services.stop()
            except Exception as exc:  # noqa: BLE001 - cleanup evidence must survive
                error = error or f"cleanup failed: {exc}"
        os.environ.pop(KEY_ENV, None)

    if evidence_path is not None and not evidence_written:
        if ledger_path is not None and attempts is None:
            attempts = collect_ledger_attempts(ledger_path, provider_diagnostics)
        full = _full_evidence(
            results,
            metrics_snapshot,
            batch_id=args.batch_id,
            run_id=args.run_id,
            error=error,
            provider_diagnostics=provider_diagnostics,
            qwen_max_output_tokens=REAL_QWEN_MAX_OUTPUT_TOKENS,
            qwen_timeout_seconds=REAL_QWEN_TIMEOUT_SECONDS,
            qwen_max_retries=REAL_QWEN_MAX_RETRIES,
            attempts=attempts,
        )
        _write_evidence(evidence_path, full)

    if ledger is not None and metrics_snapshot is not None:
        try:
            summary = _summarise(results, metrics_snapshot, error=error)
            print(
                json.dumps(
                    {"summary": summary, "evidence": str(evidence_path)},
                    ensure_ascii=True,
                    indent=2,
                ),
                flush=True,
            )
        finally:
            ledger.close()
    elif ledger is not None:
        ledger.close()

    if error is not None:
        print(f"ACCEPTANCE_STOPPED: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
