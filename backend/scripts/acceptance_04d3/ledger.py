"""Independent SQLite ledger for the 04-D-3 acceptance budget.

The ledger is intentionally outside PostgreSQL: it is acceptance tooling, not a
production business table. It stores only budget metadata and never stores API
keys, Authorization headers, request/response bodies or hidden reasoning.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from scripts.acceptance_04d3.policy import (
    BATCH_ATTEMPT_LIMIT,
    BATCH_TOKEN_LIMIT,
    ESTIMATED_AUTHORIZED,
    SCHEMA_VERSION,
    STRICT_UNPROVEN,
    TASK_ATTEMPT_LIMIT,
    TASK_TOKEN_LIMIT,
    TOKEN_POLICIES,
    AcceptanceBudgetRejected,
    AcceptanceLedgerConflict,
    AcceptanceLedgerError,
    AcceptanceUsageError,
)

RESERVED = "reserved"
SENT = "sent"
CONFIRMED = "confirmed"
FAILED = "failed"
TIMEOUT = "timeout"
UNCERTAIN = "uncertain"
USAGE_MISSING = "usage_missing"
USAGE_INVALID = "usage_invalid"
OVER_RESERVE = "over_reserve"
NOT_SENT = "not_sent"
RECOVERABLE_STOP_PREFIXES = ("provider_terminal_failure:",)

_BLOCKING_STATUSES = (
    RESERVED,
    SENT,
    UNCERTAIN,
    USAGE_MISSING,
    USAGE_INVALID,
    OVER_RESERVE,
)
_TERMINAL_STATUSES = (
    CONFIRMED,
    FAILED,
    TIMEOUT,
    UNCERTAIN,
    USAGE_MISSING,
    USAGE_INVALID,
    OVER_RESERVE,
    NOT_SENT,
)
_EFFECTIVE_TOKENS_SQL = (
    "SUM(CASE WHEN status = 'confirmed' AND total_tokens IS NOT NULL "
    "THEN total_tokens ELSE total_reserve END)"
)


@dataclass(frozen=True)
class AcceptancePolicy:
    batch_id: str
    batch_attempt_limit: int = BATCH_ATTEMPT_LIMIT
    task_attempt_limit: int = TASK_ATTEMPT_LIMIT
    batch_token_limit: int = BATCH_TOKEN_LIMIT
    task_token_limit: int = TASK_TOKEN_LIMIT
    token_policy: str = STRICT_UNPROVEN
    token_policy_authorized: bool = False
    schema_version: int = SCHEMA_VERSION

    def validate(self) -> None:
        if not self.batch_id or len(self.batch_id) > 80:
            raise ValueError("acceptance_batch_id 非法")
        for value, name in (
            (self.batch_attempt_limit, "batch_attempt_limit"),
            (self.task_attempt_limit, "task_attempt_limit"),
            (self.batch_token_limit, "batch_token_limit"),
            (self.task_token_limit, "task_token_limit"),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.token_policy not in TOKEN_POLICIES:
            raise ValueError("unknown token policy")
        if self.token_policy == ESTIMATED_AUTHORIZED and not self.token_policy_authorized:
            raise ValueError("ESTIMATED_AUTHORIZED requires explicit authorization")
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError("unsupported ledger schema version")


@dataclass(frozen=True)
class Reservation:
    attempt_id: str
    attempt_number: int
    batch_id: str
    task_id: str
    run_id: str
    purpose: str
    request_fingerprint: str
    input_reserve: int
    output_reserve: int
    total_reserve: int


@dataclass(frozen=True)
class ConfirmResult:
    attempt_id: str
    status: str
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None


@dataclass(frozen=True)
class LedgerMetrics:
    reserved_attempts: int
    transport_started_attempts: int
    http_responses_received: int
    usage_confirmed_attempts: int
    uncertain_attempts: int
    blocked_attempts: int
    batch_remaining_attempts: int
    task_remaining_attempts: dict[str, int]
    batch_remaining_tokens: int
    task_remaining_tokens: dict[str, int]
    unresolved_attempts: int
    batch_status: str


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class AcceptanceLedger:
    """One SQLite file, one fixed acceptance batch identity."""

    def __init__(self, path: Path, connection: sqlite3.Connection, policy: AcceptancePolicy):
        self.path = path
        self._conn = connection
        self.policy = policy

    # ------------------------------------------------------------- lifecycle
    @classmethod
    def initialize(cls, path: Path, policy: AcceptancePolicy) -> AcceptanceLedger:
        policy.validate()
        path = Path(path)
        if path.exists() and path.stat().st_size > 0:
            ledger = cls._open_existing(path, policy.batch_id)
            if ledger.policy.schema_version != policy.schema_version:
                raise AcceptanceLedgerError("ledger schema version mismatch")
            if ledger.policy != policy:
                raise AcceptanceLedgerConflict(
                    "existing ledger budget policy differs from requested policy"
                )
            return ledger

        connection = cls._connect(path)
        try:
            connection.executescript(
                """
                CREATE TABLE meta (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    batch_id TEXT NOT NULL,
                    schema_version INTEGER NOT NULL,
                    batch_status TEXT NOT NULL,
                    stop_reason TEXT,
                    token_policy TEXT NOT NULL,
                    token_policy_authorized INTEGER NOT NULL,
                    batch_attempt_limit INTEGER NOT NULL,
                    task_attempt_limit INTEGER NOT NULL,
                    batch_token_limit INTEGER NOT NULL,
                    task_token_limit INTEGER NOT NULL,
                    blocked_attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE attempts (
                    attempt_id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    request_fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL,
                    http_status INTEGER,
                    input_reserve INTEGER NOT NULL,
                    output_reserve INTEGER NOT NULL,
                    total_reserve INTEGER NOT NULL,
                    prompt_tokens INTEGER,
                    completion_tokens INTEGER,
                    total_tokens INTEGER,
                    usage_status TEXT NOT NULL,
                    error_class TEXT,
                    uncertain_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX idx_attempts_batch ON attempts(batch_id);
                CREATE INDEX idx_attempts_task ON attempts(batch_id, task_id);
                CREATE TABLE IF NOT EXISTS recovery_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT NOT NULL,
                    previous_stop_reason TEXT NOT NULL,
                    recovery_reason TEXT NOT NULL,
                    remaining_attempts INTEGER NOT NULL,
                    remaining_tokens INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            now = _utc_now()
            connection.execute(
                """
                INSERT INTO meta (
                    id, batch_id, schema_version, batch_status, token_policy,
                    token_policy_authorized, batch_attempt_limit, task_attempt_limit,
                    batch_token_limit, task_token_limit, created_at, updated_at
                ) VALUES (1, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    policy.batch_id,
                    policy.schema_version,
                    policy.token_policy,
                    int(policy.token_policy_authorized),
                    policy.batch_attempt_limit,
                    policy.task_attempt_limit,
                    policy.batch_token_limit,
                    policy.task_token_limit,
                    now,
                    now,
                ),
            )
            connection.commit()
        except Exception:
            connection.close()
            raise
        return cls(path, connection, policy)

    @classmethod
    def open_existing(cls, path: Path, batch_id: str) -> AcceptanceLedger:
        return cls._open_existing(Path(path), batch_id)

    @classmethod
    def _open_existing(cls, path: Path, batch_id: str) -> AcceptanceLedger:
        if not path.exists() or path.stat().st_size == 0:
            raise AcceptanceLedgerError("acceptance ledger does not exist")
        connection = cls._connect(path)
        try:
            meta = connection.execute("SELECT * FROM meta WHERE id = 1").fetchone()
        except sqlite3.DatabaseError as exc:
            connection.close()
            raise AcceptanceLedgerError("acceptance ledger is corrupt") from exc
        if meta is None:
            connection.close()
            raise AcceptanceLedgerError("acceptance ledger has no meta row")
        if meta["schema_version"] != SCHEMA_VERSION:
            connection.close()
            raise AcceptanceLedgerError("acceptance ledger schema version mismatch")
        if meta["batch_id"] != batch_id:
            connection.close()
            raise AcceptanceLedgerConflict("acceptance ledger belongs to another batch")
        policy = AcceptancePolicy(
            batch_id=str(meta["batch_id"]),
            batch_attempt_limit=int(meta["batch_attempt_limit"]),
            task_attempt_limit=int(meta["task_attempt_limit"]),
            batch_token_limit=int(meta["batch_token_limit"]),
            task_token_limit=int(meta["task_token_limit"]),
            token_policy=str(meta["token_policy"]),
            token_policy_authorized=bool(meta["token_policy_authorized"]),
            schema_version=int(meta["schema_version"]),
        )
        return cls(path, connection, policy)

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection:
        try:
            connection = sqlite3.connect(
                str(path), isolation_level=None, timeout=5.0, check_same_thread=False
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA foreign_keys = ON")
        except sqlite3.DatabaseError as exc:
            raise AcceptanceLedgerError("cannot open acceptance ledger") from exc
        return connection

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except BaseException as exc:
            # Budget/Usage refusals intentionally persist their blocked counter
            # and stopped/over-reserve status before propagating.
            if isinstance(exc, AcceptanceBudgetRejected):
                self._conn.commit()
            else:
                self._conn.rollback()
            raise
        else:
            self._conn.commit()

    def _meta(self) -> sqlite3.Row:
        row = self._conn.execute("SELECT * FROM meta WHERE id = 1").fetchone()
        if row is None:
            raise AcceptanceLedgerError("acceptance ledger meta row missing")
        return row

    def _assert_batch(self, batch_id: str) -> sqlite3.Row:
        meta = self._meta()
        if meta["batch_id"] != batch_id:
            raise AcceptanceLedgerConflict("reservation batch identity mismatch")
        if meta["batch_status"] != "open":
            self._record_blocked(self._conn, "batch_stopped")
            raise AcceptanceBudgetRejected("acceptance batch is stopped")
        return meta

    def _unresolved_count(self, batch_id: str) -> int:
        placeholders = ",".join("?" for _ in _BLOCKING_STATUSES)
        row = self._conn.execute(
            f"SELECT COUNT(*) AS n FROM attempts WHERE batch_id = ? AND status IN ({placeholders})",
            (batch_id, *_BLOCKING_STATUSES),
        ).fetchone()
        return int(row["n"])

    @staticmethod
    def _effective_tokens(
        connection: sqlite3.Connection, where: str, args: tuple[object, ...]
    ) -> int:
        row = connection.execute(
            f"SELECT COALESCE({_EFFECTIVE_TOKENS_SQL}, 0) AS total FROM attempts WHERE {where}",
            args,
        ).fetchone()
        return int(row["total"])

    # ------------------------------------------------------------- reservation
    def reserve(
        self,
        *,
        task_id: str,
        run_id: str,
        purpose: str,
        request_fingerprint: str,
        input_reserve: int,
        output_reserve: int,
    ) -> Reservation:
        if not task_id or not run_id or not purpose:
            raise AcceptanceBudgetRejected("task/run/purpose must not be empty")
        if input_reserve < 0 or output_reserve < 0:
            raise AcceptanceBudgetRejected("token reservations must be non-negative")
        total_reserve = input_reserve + output_reserve
        if total_reserve <= 0:
            raise AcceptanceBudgetRejected("token reservation must be positive")

        with self._transaction() as connection:
            meta = self._assert_batch(self.policy.batch_id)
            unresolved = self._unresolved_count(self.policy.batch_id)
            if unresolved:
                self._record_blocked(connection, "unresolved_attempt")
                raise AcceptanceBudgetRejected("unresolved attempt blocks new reservation")
            attempt_row = connection.execute(
                "SELECT COUNT(*) AS n FROM attempts WHERE batch_id = ?",
                (self.policy.batch_id,),
            ).fetchone()
            task_row = connection.execute(
                "SELECT COUNT(*) AS n FROM attempts WHERE batch_id = ? AND task_id = ?",
                (self.policy.batch_id, task_id),
            ).fetchone()
            batch_attempts = int(attempt_row["n"])
            task_attempts = int(task_row["n"])
            if batch_attempts + 1 > meta["batch_attempt_limit"]:
                self._record_blocked(connection, "batch_attempt_limit")
                raise AcceptanceBudgetRejected("batch HTTP attempt budget exhausted")
            if task_attempts + 1 > meta["task_attempt_limit"]:
                self._record_blocked(connection, "task_attempt_limit")
                raise AcceptanceBudgetRejected("task HTTP attempt budget exhausted")

            batch_tokens = self._effective_tokens(
                connection, "batch_id = ?", (self.policy.batch_id,)
            )
            task_tokens = self._effective_tokens(
                connection,
                "batch_id = ? AND task_id = ?",
                (self.policy.batch_id, task_id),
            )
            if batch_tokens + total_reserve > meta["batch_token_limit"]:
                self._record_blocked(connection, "batch_token_limit")
                raise AcceptanceBudgetRejected("batch token reservation budget exhausted")
            if task_tokens + total_reserve > meta["task_token_limit"]:
                self._record_blocked(connection, "task_token_limit")
                raise AcceptanceBudgetRejected("task token reservation budget exhausted")

            attempt_id = str(uuid.uuid4())
            attempt_number = batch_attempts + 1
            now = _utc_now()
            connection.execute(
                """
                INSERT INTO attempts (
                    attempt_id, batch_id, task_id, run_id, purpose,
                    request_fingerprint, status, input_reserve, output_reserve,
                    total_reserve, usage_status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    attempt_id,
                    self.policy.batch_id,
                    task_id,
                    run_id,
                    purpose,
                    request_fingerprint,
                    RESERVED,
                    input_reserve,
                    output_reserve,
                    total_reserve,
                    now,
                    now,
                ),
            )
            connection.execute(
                "UPDATE meta SET updated_at = ? WHERE id = 1",
                (now,),
            )
        return Reservation(
            attempt_id=attempt_id,
            attempt_number=attempt_number,
            batch_id=self.policy.batch_id,
            task_id=task_id,
            run_id=run_id,
            purpose=purpose,
            request_fingerprint=request_fingerprint,
            input_reserve=input_reserve,
            output_reserve=output_reserve,
            total_reserve=total_reserve,
        )

    @staticmethod
    def _record_blocked(connection: sqlite3.Connection, reason: str) -> None:
        connection.execute(
            "UPDATE meta SET blocked_attempts = blocked_attempts + 1, updated_at = ? WHERE id = 1",
            (_utc_now(),),
        )

    def mark_sent(self, attempt_id: str, http_status: int | None = None) -> None:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT status FROM attempts WHERE attempt_id = ? AND batch_id = ?",
                (attempt_id, self.policy.batch_id),
            ).fetchone()
            if row is None:
                raise AcceptanceLedgerError("unknown attempt reservation")
            if row["status"] != RESERVED:
                raise AcceptanceBudgetRejected("attempt reservation is not reusable")
            connection.execute(
                "UPDATE attempts SET status = ?, http_status = ?, updated_at = ? "
                "WHERE attempt_id = ?",
                (SENT, http_status, _utc_now(), attempt_id),
            )

    def record_response(self, attempt_id: str, http_status: int) -> None:
        with self._transaction() as connection:
            connection.execute(
                "UPDATE attempts SET http_status = ?, updated_at = ? WHERE attempt_id = ?",
                (http_status, _utc_now(), attempt_id),
            )

    def record_blocked_reason(self, reason: str) -> None:
        """Persist a transport-boundary rejection that has no reservation."""
        with self._transaction() as connection:
            self._record_blocked(connection, reason)

    def fail(
        self,
        attempt_id: str,
        *,
        error_class: str,
        uncertain_reason: str | None = None,
        timeout: bool = False,
    ) -> None:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT status FROM attempts WHERE attempt_id = ? AND batch_id = ?",
                (attempt_id, self.policy.batch_id),
            ).fetchone()
            if row is None:
                raise AcceptanceLedgerError("unknown attempt reservation")
            if row["status"] in _TERMINAL_STATUSES:
                return
            status = TIMEOUT if timeout else (UNCERTAIN if uncertain_reason else FAILED)
            connection.execute(
                "UPDATE attempts SET status = ?, error_class = ?, uncertain_reason = ?, "
                "usage_status = 'not_applicable', updated_at = ? WHERE attempt_id = ?",
                (status, error_class[:200], uncertain_reason, _utc_now(), attempt_id),
            )

    def mark_not_sent(self, attempt_id: str, reason: str) -> None:
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT status FROM attempts WHERE attempt_id = ? AND batch_id = ?",
                (attempt_id, self.policy.batch_id),
            ).fetchone()
            if row is None:
                raise AcceptanceLedgerError("unknown attempt reservation")
            if row["status"] in _TERMINAL_STATUSES:
                return
            connection.execute(
                "UPDATE attempts SET status = ?, error_class = ?, usage_status = 'not_applicable', "
                "updated_at = ? WHERE attempt_id = ?",
                (NOT_SENT, reason[:200], _utc_now(), attempt_id),
            )

    # ------------------------------------------------------------- usage
    def confirm(
        self,
        attempt_id: str,
        *,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        total_tokens: int | None,
        usage_reported: bool,
    ) -> ConfirmResult:
        for value in (prompt_tokens, completion_tokens, total_tokens):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise AcceptanceUsageError("usage counters must be non-negative integers")

        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM attempts WHERE attempt_id = ? AND batch_id = ?",
                (attempt_id, self.policy.batch_id),
            ).fetchone()
            if row is None:
                raise AcceptanceLedgerError("unknown attempt reservation")
            if row["status"] in (CONFIRMED, USAGE_MISSING, USAGE_INVALID, OVER_RESERVE):
                same = (
                    row["prompt_tokens"],
                    row["completion_tokens"],
                    row["total_tokens"],
                ) == (prompt_tokens, completion_tokens, total_tokens)
                if same:
                    return ConfirmResult(
                        attempt_id=attempt_id,
                        status="already_confirmed",
                        prompt_tokens=row["prompt_tokens"],
                        completion_tokens=row["completion_tokens"],
                        total_tokens=row["total_tokens"],
                    )
                raise AcceptanceUsageError("attempt was already confirmed with different usage")
            if row["status"] not in (RESERVED, SENT):
                raise AcceptanceUsageError(f"attempt status {row['status']} cannot be confirmed")

            if not usage_reported or (
                prompt_tokens is None and completion_tokens is None and total_tokens is None
            ):
                connection.execute(
                    "UPDATE attempts SET status = ?, usage_status = 'missing', "
                    "updated_at = ? WHERE attempt_id = ?",
                    (USAGE_MISSING, _utc_now(), attempt_id),
                )
                self._stop_in_transaction(connection, "usage_missing")
                return ConfirmResult(attempt_id, "missing", None, None, None)

            if total_tokens is None:
                if prompt_tokens is None or completion_tokens is None:
                    connection.execute(
                        "UPDATE attempts SET status = ?, usage_status = 'invalid', "
                        "error_class = 'incomplete_usage', updated_at = ? WHERE attempt_id = ?",
                        (USAGE_INVALID, _utc_now(), attempt_id),
                    )
                    self._stop_in_transaction(connection, "usage_invalid")
                    raise AcceptanceUsageError("usage lacks a usable total")
                total_tokens = prompt_tokens + completion_tokens
            elif (
                prompt_tokens is not None
                and completion_tokens is not None
                and total_tokens != prompt_tokens + completion_tokens
            ):
                connection.execute(
                    "UPDATE attempts SET status = ?, usage_status = 'invalid', "
                    "error_class = 'usage_total_mismatch', updated_at = ? WHERE attempt_id = ?",
                    (USAGE_INVALID, _utc_now(), attempt_id),
                )
                self._stop_in_transaction(connection, "usage_invalid")
                raise AcceptanceUsageError("usage total does not equal input + output")

            if total_tokens > row["total_reserve"]:
                connection.execute(
                    "UPDATE attempts SET status = ?, usage_status = 'over_reserve', "
                    "prompt_tokens = ?, completion_tokens = ?, total_tokens = ?, "
                    "error_class = 'usage_over_reserve', updated_at = ? WHERE attempt_id = ?",
                    (
                        OVER_RESERVE,
                        prompt_tokens,
                        completion_tokens,
                        total_tokens,
                        _utc_now(),
                        attempt_id,
                    ),
                )
                self._stop_in_transaction(connection, "usage_over_reserve")
                raise AcceptanceUsageError("actual usage exceeds the attempt reservation")

            connection.execute(
                "UPDATE attempts SET status = ?, usage_status = 'reported', "
                "prompt_tokens = ?, completion_tokens = ?, total_tokens = ?, updated_at = ? "
                "WHERE attempt_id = ?",
                (CONFIRMED, prompt_tokens, completion_tokens, total_tokens, _utc_now(), attempt_id),
            )
            batch_total = self._effective_tokens(
                connection, "batch_id = ?", (self.policy.batch_id,)
            )
            task_total = self._effective_tokens(
                connection,
                "batch_id = ? AND task_id = ?",
                (self.policy.batch_id, str(row["task_id"])),
            )
            meta = self._meta()
            if batch_total > meta["batch_token_limit"] or task_total > meta["task_token_limit"]:
                connection.execute(
                    "UPDATE attempts SET status = ?, usage_status = 'over_reserve', "
                    "error_class = 'usage_over_budget', updated_at = ? WHERE attempt_id = ?",
                    (OVER_RESERVE, _utc_now(), attempt_id),
                )
                self._stop_in_transaction(connection, "usage_over_budget")
                raise AcceptanceUsageError("confirmed cumulative usage exceeds budget")
        return ConfirmResult(
            attempt_id=attempt_id,
            status="confirmed",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )

    def _stop_in_transaction(self, connection: sqlite3.Connection, reason: str) -> None:
        connection.execute(
            "UPDATE meta SET batch_status = 'stopped', stop_reason = ?, updated_at = ? "
            "WHERE id = 1",
            (reason[:200], _utc_now()),
        )

    def stop(self, reason: str) -> None:
        with self._transaction() as connection:
            self._stop_in_transaction(connection, reason)

    def resume_stopped(self, *, confirmed_batch_id: str, reason: str) -> dict[str, int | str]:
        """Explicitly lift only a recoverable provider-terminal stop.

        The original attempts, reserved tokens and stop reason are preserved.
        Ledger corruption, identity mismatch and unresolved attempts remain
        non-recoverable and fail closed.
        """
        if confirmed_batch_id != self.policy.batch_id:
            raise AcceptanceLedgerError("resume confirmation does not match batch identity")
        if not reason.strip():
            raise AcceptanceLedgerError("resume reason is required")
        with self._transaction() as connection:
            meta = self._meta()
            if meta["batch_status"] != "stopped":
                raise AcceptanceLedgerError("only a stopped batch can be resumed")
            stop_reason = str(meta["stop_reason"] or "")
            if not stop_reason.startswith(RECOVERABLE_STOP_PREFIXES):
                raise AcceptanceLedgerError(f"stop reason is not recoverable: {stop_reason[:200]}")
            if self._unresolved_count(self.policy.batch_id):
                raise AcceptanceLedgerError("unresolved attempts block resume")
            remaining_attempts = max(
                0, int(meta["batch_attempt_limit"]) - self._batch_attempt_count(connection)
            )
            remaining_tokens = max(
                0,
                int(meta["batch_token_limit"])
                - self._effective_tokens(connection, "batch_id = ?", (self.policy.batch_id,)),
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS recovery_log ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "batch_id TEXT NOT NULL,"
                "previous_stop_reason TEXT NOT NULL,"
                "recovery_reason TEXT NOT NULL,"
                "remaining_attempts INTEGER NOT NULL,"
                "remaining_tokens INTEGER NOT NULL,"
                "created_at TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO recovery_log (batch_id, previous_stop_reason, recovery_reason, "
                "remaining_attempts, remaining_tokens, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    self.policy.batch_id,
                    stop_reason,
                    reason.strip()[:200],
                    remaining_attempts,
                    remaining_tokens,
                    _utc_now(),
                ),
            )
            connection.execute(
                "UPDATE meta SET batch_status = 'open', stop_reason = NULL, updated_at = ? "
                "WHERE id = 1",
                (_utc_now(),),
            )
            return {
                "batch_id": self.policy.batch_id,
                "previous_stop_reason": stop_reason,
                "remaining_attempts": remaining_attempts,
                "remaining_tokens": remaining_tokens,
            }

    def _batch_attempt_count(self, connection: sqlite3.Connection) -> int:
        row = connection.execute(
            "SELECT COUNT(*) AS n FROM attempts WHERE batch_id = ?",
            (self.policy.batch_id,),
        ).fetchone()
        return int(row["n"])

    # ------------------------------------------------------------- metrics
    def metrics(self) -> LedgerMetrics:
        connection = self._conn
        meta = self._meta()
        status_rows = connection.execute(
            "SELECT status, COUNT(*) AS n FROM attempts WHERE batch_id = ? GROUP BY status",
            (self.policy.batch_id,),
        ).fetchall()
        counts = {str(row["status"]): int(row["n"]) for row in status_rows}
        batch_attempts = sum(counts.values())
        task_rows = connection.execute(
            "SELECT task_id, COUNT(*) AS n FROM attempts WHERE batch_id = ? GROUP BY task_id",
            (self.policy.batch_id,),
        ).fetchall()
        task_attempts = {str(row["task_id"]): int(row["n"]) for row in task_rows}
        task_token_rows = connection.execute(
            f"SELECT task_id, COALESCE({_EFFECTIVE_TOKENS_SQL}, 0) AS total "
            "FROM attempts WHERE batch_id = ? GROUP BY task_id",
            (self.policy.batch_id,),
        ).fetchall()
        task_tokens = {str(row["task_id"]): int(row["total"]) for row in task_token_rows}
        batch_tokens = self._effective_tokens(connection, "batch_id = ?", (self.policy.batch_id,))
        transport_started = sum(
            counts.get(status, 0)
            for status in (SENT, CONFIRMED, USAGE_MISSING, USAGE_INVALID, OVER_RESERVE)
        ) + sum(counts.get(status, 0) for status in (FAILED, TIMEOUT, UNCERTAIN))
        responses = int(
            connection.execute(
                "SELECT COUNT(*) FROM attempts WHERE batch_id = ? AND http_status IS NOT NULL",
                (self.policy.batch_id,),
            ).fetchone()[0]
        )
        uncertain = sum(
            counts.get(status, 0)
            for status in (RESERVED, UNCERTAIN, TIMEOUT, USAGE_MISSING, USAGE_INVALID, OVER_RESERVE)
        )
        return LedgerMetrics(
            reserved_attempts=batch_attempts,
            transport_started_attempts=transport_started,
            http_responses_received=responses,
            usage_confirmed_attempts=counts.get(CONFIRMED, 0),
            uncertain_attempts=uncertain,
            blocked_attempts=int(meta["blocked_attempts"]),
            batch_remaining_attempts=max(0, int(meta["batch_attempt_limit"]) - batch_attempts),
            task_remaining_attempts={
                task_id: max(0, int(meta["task_attempt_limit"]) - used)
                for task_id, used in task_attempts.items()
            },
            batch_remaining_tokens=max(0, int(meta["batch_token_limit"]) - batch_tokens),
            task_remaining_tokens={
                task_id: max(0, int(meta["task_token_limit"]) - used)
                for task_id, used in task_tokens.items()
            },
            unresolved_attempts=self._unresolved_count(self.policy.batch_id),
            batch_status=str(meta["batch_status"]),
        )

    def assert_real_execution_allowed(self) -> None:
        """Fail closed unless strict proof or explicit estimate authorization exists."""
        meta = self._meta()
        if meta["batch_status"] != "open":
            raise AcceptanceBudgetRejected("acceptance batch is stopped")
        if meta["token_policy"] == STRICT_UNPROVEN:
            raise AcceptanceBudgetRejected("STRICT_UNPROVEN forbids real execution")
        if not bool(meta["token_policy_authorized"]):
            raise AcceptanceBudgetRejected("token policy is not explicitly authorized")
        if self._unresolved_count(self.policy.batch_id):
            raise AcceptanceBudgetRejected("unresolved attempt blocks real execution")


__all__ = [
    "AcceptanceLedger",
    "AcceptancePolicy",
    "ConfirmResult",
    "LedgerMetrics",
    "Reservation",
]
