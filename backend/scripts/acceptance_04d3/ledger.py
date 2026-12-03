"""Independent SQLite ledger for the 04-D-3 acceptance budget.

The ledger is intentionally outside PostgreSQL: it is acceptance tooling, not a
production business table. It stores only budget metadata and never stores API
keys, Authorization headers, request/response bodies or hidden reasoning.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.acceptance_04d3.policy import (
    BATCH_ATTEMPT_LIMIT,
    BATCH_TOKEN_LIMIT,
    ESTIMATED_AUTHORIZED,
    REAL_QWEN_MAX_OUTPUT_TOKENS,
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
APPROVED_PARENT_BATCH_ID = "d3w-2026-12-01"
INHERITANCE_POLICY_VERSION = "budget-inheritance-v2"
INHERITANCE_TRIGGERS = {
    "child_batches_immutable_fields": "child_batches",
    "child_batches_no_delete": "child_batches",
    "inheritance_audit_no_update": "inheritance_audit",
    "inheritance_audit_no_delete": "inheritance_audit",
}
_BATCH_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{3,80}$")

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


@dataclass(frozen=True)
class InheritanceExpectations:
    """Pinned integrity expectations for the audited source batch.

    These values are intentionally exact: the source batch must match the
    reviewed 12-attempt / 23,967-Token accounting before any budget is
    inherited.
    """

    parent_attempt_limit: int = 30
    parent_token_limit: int = 60_000
    task_attempt_limit: int = TASK_ATTEMPT_LIMIT
    task_token_limit: int = TASK_TOKEN_LIMIT
    total_attempts: int = 12
    confirmed_attempts: int = 9
    failed_attempts: int = 2
    uncertain_attempts: int = 1
    confirmed_tokens: int = 14_092
    failed_reserve_tokens: int = 4_136
    uncertain_reserve_tokens: int = 5_739
    remaining_attempts: int = 18
    remaining_tokens: int = 36_033
    output_reserve: int = REAL_QWEN_MAX_OUTPUT_TOKENS


@dataclass(frozen=True)
class InheritanceResult:
    parent_batch_id: str
    child_batch_id: str
    inherited_attempts: int
    inherited_tokens: int
    uncertain_attempts_carried_as_consumed: int
    source_snapshot_hash: str
    audit_id: int


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class AcceptanceLedger:
    """SQLite ledger with one primary batch and append-only child batches."""

    def __init__(
        self,
        path: Path,
        connection: sqlite3.Connection,
        policy: AcceptancePolicy,
        *,
        parent_batch_id: str | None = None,
    ):
        self.path = path
        self._conn = connection
        self.policy = policy
        self.parent_batch_id = parent_batch_id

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
            cls._ensure_inheritance_schema(connection)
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
            try:
                child = connection.execute(
                    "SELECT * FROM child_batches WHERE batch_id = ?", (batch_id,)
                ).fetchone()
            except sqlite3.DatabaseError:
                child = None
            if child is None:
                connection.close()
                raise AcceptanceLedgerConflict("acceptance ledger belongs to another batch")
            if child["schema_version"] != SCHEMA_VERSION:
                connection.close()
                raise AcceptanceLedgerError("acceptance ledger schema version mismatch")
            policy = AcceptancePolicy(
                batch_id=str(child["batch_id"]),
                batch_attempt_limit=int(child["batch_attempt_limit"]),
                task_attempt_limit=int(child["task_attempt_limit"]),
                batch_token_limit=int(child["batch_token_limit"]),
                task_token_limit=int(child["task_token_limit"]),
                token_policy=str(child["token_policy"]),
                token_policy_authorized=bool(child["token_policy_authorized"]),
                schema_version=int(child["schema_version"]),
            )
            policy.validate()
            ledger = cls(
                path,
                connection,
                policy,
                parent_batch_id=str(child["parent_batch_id"]),
            )
            try:
                ledger.verify_inheritance()
            except BaseException:
                connection.close()
                raise
            return ledger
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

    @staticmethod
    def _ensure_inheritance_schema(connection: sqlite3.Connection) -> None:
        """Create append-only child-batch and inheritance-audit tables.

        The unique constraints are the durable one-time inheritance guard; the
        triggers make the audit row immutable.
        """
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS child_batches (
                batch_id TEXT PRIMARY KEY,
                parent_batch_id TEXT NOT NULL UNIQUE,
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
            CREATE TABLE IF NOT EXISTS inheritance_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                parent_batch_id TEXT NOT NULL UNIQUE,
                child_batch_id TEXT NOT NULL UNIQUE,
                source_snapshot_hash TEXT NOT NULL,
                inherited_attempts INTEGER NOT NULL,
                inherited_tokens INTEGER NOT NULL,
                uncertain_attempts_carried_as_consumed INTEGER NOT NULL,
                inheritance_timestamp TEXT NOT NULL,
                inheritance_policy_version TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS inheritance_audit_no_update
            BEFORE UPDATE ON inheritance_audit
            BEGIN
                SELECT RAISE(ABORT, 'inheritance audit is append-only');
            END;
            CREATE TRIGGER IF NOT EXISTS inheritance_audit_no_delete
            BEFORE DELETE ON inheritance_audit
            BEGIN
                SELECT RAISE(ABORT, 'inheritance audit is append-only');
            END;
            CREATE TRIGGER IF NOT EXISTS child_batches_immutable_fields
            BEFORE UPDATE OF batch_id, parent_batch_id, schema_version,
                token_policy, token_policy_authorized, batch_attempt_limit,
                task_attempt_limit, batch_token_limit, task_token_limit,
                created_at ON child_batches
            BEGIN
                SELECT RAISE(ABORT, 'child batch budget identity is immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS child_batches_no_delete
            BEFORE DELETE ON child_batches
            BEGIN
                SELECT RAISE(ABORT, 'child batch cannot be deleted');
            END;
            """
        )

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

    @property
    def _is_primary(self) -> bool:
        return self.parent_batch_id is None

    def _batch_meta(self) -> sqlite3.Row:
        meta = self._meta()
        if str(meta["batch_id"]) == self.policy.batch_id:
            return meta
        try:
            row = self._conn.execute(
                "SELECT * FROM child_batches WHERE batch_id = ?",
                (self.policy.batch_id,),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            raise AcceptanceLedgerError("child batch metadata is missing") from exc
        if row is None:
            raise AcceptanceLedgerError("acceptance batch metadata missing")
        return row

    def _touch_batch(self, connection: sqlite3.Connection, timestamp: str) -> None:
        if self._is_primary:
            connection.execute("UPDATE meta SET updated_at = ? WHERE id = 1", (timestamp,))
        else:
            connection.execute(
                "UPDATE child_batches SET updated_at = ? WHERE batch_id = ?",
                (timestamp, self.policy.batch_id),
            )

    def _update_batch_state(self, connection: sqlite3.Connection, **fields: object) -> None:
        allowed = {"batch_status", "stop_reason", "blocked_attempts"}
        unknown = set(fields) - allowed
        if unknown:
            raise AcceptanceLedgerError(f"unsupported batch state update: {sorted(unknown)}")
        now = _utc_now()
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = [*fields.values(), now]
        if self._is_primary:
            connection.execute(
                f"UPDATE meta SET {assignments}, updated_at = ? WHERE id = 1",
                (*values,),
            )
        else:
            connection.execute(
                f"UPDATE child_batches SET {assignments}, updated_at = ? WHERE batch_id = ?",
                (*values, self.policy.batch_id),
            )

    def _is_sealed(self, batch_id: str) -> bool:
        """A parent batch with an inheritance audit row is permanently sealed."""
        try:
            row = self._conn.execute(
                "SELECT 1 FROM inheritance_audit WHERE parent_batch_id = ? LIMIT 1",
                (batch_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            return False
        return row is not None

    def _assert_batch(self, batch_id: str) -> sqlite3.Row:
        if self._is_sealed(batch_id):
            raise AcceptanceBudgetRejected("acceptance batch is sealed by budget inheritance")
        meta = self._batch_meta()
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
        if self.is_inherited:
            self.verify_inheritance()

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
            self._touch_batch(connection, now)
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

    def _record_blocked(self, connection: sqlite3.Connection, reason: str) -> None:
        del reason  # the reason is represented by the caller's rejection
        now = _utc_now()
        if self._is_primary:
            connection.execute(
                "UPDATE meta SET blocked_attempts = blocked_attempts + 1, updated_at = ? "
                "WHERE id = 1",
                (now,),
            )
        else:
            connection.execute(
                "UPDATE child_batches SET blocked_attempts = blocked_attempts + 1, "
                "updated_at = ? WHERE batch_id = ?",
                (now, self.policy.batch_id),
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
            meta = self._batch_meta()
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
        self._update_batch_state(
            connection,
            batch_status="stopped",
            stop_reason=reason[:200],
        )

    def stop(self, reason: str) -> None:
        if self._is_sealed(self.policy.batch_id):
            raise AcceptanceLedgerError("sealed batch cannot be stopped or modified")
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
        if self._is_sealed(self.policy.batch_id):
            raise AcceptanceLedgerError("batch is sealed by budget inheritance and cannot resume")
        with self._transaction() as connection:
            meta = self._batch_meta()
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
            self._update_batch_state(
                connection,
                batch_status="open",
                stop_reason=None,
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

    # ------------------------------------------------------- budget inheritance
    @property
    def is_inherited(self) -> bool:
        return self.parent_batch_id is not None

    def inheritance_record(self) -> dict[str, object] | None:
        try:
            row = self._conn.execute(
                "SELECT * FROM inheritance_audit WHERE child_batch_id = ?",
                (self.policy.batch_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        return dict(row) if row is not None else None

    @staticmethod
    def _assert_inheritance_triggers(connection: sqlite3.Connection) -> None:
        placeholders = ",".join("?" for _ in INHERITANCE_TRIGGERS)
        rows = connection.execute(
            f"SELECT name, tbl_name FROM sqlite_master "
            f"WHERE type = 'trigger' AND name IN ({placeholders})",
            tuple(INHERITANCE_TRIGGERS),
        ).fetchall()
        found = {str(row["name"]): str(row["tbl_name"]) for row in rows}
        if found != INHERITANCE_TRIGGERS:
            raise AcceptanceLedgerError("inheritance protection triggers are missing")

    @classmethod
    def _build_expected_snapshot(
        cls,
        source: sqlite3.Row,
        rows: list[sqlite3.Row],
        *,
        expected: InheritanceExpectations,
    ) -> tuple[dict[str, object], str, dict[str, Any]]:
        """Build the canonical parent snapshot used for hashing and verification."""
        parent_attempt_limit = int(source["batch_attempt_limit"])
        parent_token_limit = int(source["batch_token_limit"])
        task_attempt_limit = int(source["task_attempt_limit"])
        task_token_limit = int(source["task_token_limit"])
        if (
            parent_attempt_limit != expected.parent_attempt_limit
            or parent_token_limit != expected.parent_token_limit
            or task_attempt_limit != expected.task_attempt_limit
            or task_token_limit != expected.task_token_limit
            or expected.output_reserve != REAL_QWEN_MAX_OUTPUT_TOKENS
        ):
            raise AcceptanceLedgerError("source batch budget baseline mismatch")

        counts = {CONFIRMED: 0, FAILED: 0, UNCERTAIN: 0}
        confirmed_tokens = 0
        failed_reserve = 0
        uncertain_reserve = 0
        for row in rows:
            status = str(row["status"])
            if int(row["total_reserve"]) != int(row["input_reserve"]) + int(row["output_reserve"]):
                raise AcceptanceLedgerError("attempt reservation accounting is inconsistent")
            if status == CONFIRMED:
                counts[CONFIRMED] += 1
                total = row["total_tokens"]
                if (
                    total is None
                    or str(row["usage_status"]) != "reported"
                    or int(total) > int(row["total_reserve"])
                ):
                    raise AcceptanceLedgerError("confirmed attempt usage is incomplete")
                confirmed_tokens += int(total)
            elif status == FAILED:
                counts[FAILED] += 1
                if row["total_tokens"] is not None:
                    raise AcceptanceLedgerError("failed attempt carries confirmed usage")
                failed_reserve += int(row["total_reserve"])
            elif status == UNCERTAIN:
                counts[UNCERTAIN] += 1
                if row["total_tokens"] is not None or not row["uncertain_reason"]:
                    raise AcceptanceLedgerError("uncertain attempt accounting is incomplete")
                uncertain_reserve += int(row["total_reserve"])
            else:
                raise AcceptanceLedgerError(f"unsupported source attempt status: {status}")

        if (
            len(rows) != expected.total_attempts
            or counts[CONFIRMED] != expected.confirmed_attempts
            or counts[FAILED] != expected.failed_attempts
            or counts[UNCERTAIN] != expected.uncertain_attempts
            or confirmed_tokens != expected.confirmed_tokens
            or failed_reserve != expected.failed_reserve_tokens
            or uncertain_reserve != expected.uncertain_reserve_tokens
        ):
            raise AcceptanceLedgerError("source batch attempt classification mismatch")

        effective_tokens = confirmed_tokens + failed_reserve + uncertain_reserve
        remaining_attempts = parent_attempt_limit - len(rows)
        remaining_tokens = parent_token_limit - effective_tokens
        if (
            remaining_attempts != expected.remaining_attempts
            or remaining_tokens != expected.remaining_tokens
        ):
            raise AcceptanceLedgerError("source batch remaining budget mismatch")
        if remaining_attempts <= 0 or remaining_tokens <= 0:
            raise AcceptanceLedgerError("source batch has no inheritable budget")

        snapshot: dict[str, object] = {
            "parent_batch_id": str(source["batch_id"]),
            "source": dict(source),
            "attempts": [dict(row) for row in rows],
            "counts": counts,
            "confirmed_tokens": confirmed_tokens,
            "failed_reserve_tokens": failed_reserve,
            "uncertain_reserve_tokens": uncertain_reserve,
            "effective_tokens": effective_tokens,
            "remaining_attempts": remaining_attempts,
            "remaining_tokens": remaining_tokens,
            "output_reserve": expected.output_reserve,
            "inheritance_policy_version": INHERITANCE_POLICY_VERSION,
        }
        snapshot_hash = hashlib.sha256(
            json.dumps(
                snapshot,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()
        stats: dict[str, Any] = {
            "counts": counts,
            "confirmed_tokens": confirmed_tokens,
            "failed_reserve_tokens": failed_reserve,
            "uncertain_reserve_tokens": uncertain_reserve,
            "effective_tokens": effective_tokens,
            "remaining_attempts": remaining_attempts,
            "remaining_tokens": remaining_tokens,
        }
        return snapshot, snapshot_hash, stats

    def verify_inheritance(self) -> dict[str, object]:
        """Recompute and verify the parent snapshot for an inherited child batch."""
        if not self.is_inherited:
            raise AcceptanceLedgerError("ledger is not an inherited child batch")
        expected = InheritanceExpectations()
        parent_batch_id = self.parent_batch_id
        if parent_batch_id != APPROVED_PARENT_BATCH_ID:
            raise AcceptanceLedgerError("inherited parent batch is not the approved source")
        child = self._batch_meta()
        if str(child["parent_batch_id"]) != parent_batch_id:
            raise AcceptanceLedgerError("child batch parent identity mismatch")
        record = self.inheritance_record()
        if record is None:
            raise AcceptanceLedgerError("inheritance audit record is missing")
        if str(record["inheritance_policy_version"]) != INHERITANCE_POLICY_VERSION:
            raise AcceptanceLedgerError("inheritance policy version mismatch")
        if (
            str(record["parent_batch_id"]) != parent_batch_id
            or str(record["child_batch_id"]) != self.policy.batch_id
        ):
            raise AcceptanceLedgerError("inheritance audit identity mismatch")
        meta = self._meta()
        if str(meta["batch_id"]) != parent_batch_id:
            raise AcceptanceLedgerError("inherited parent batch is missing")
        if str(meta["batch_status"]) != "stopped":
            raise AcceptanceLedgerError("inherited parent batch is not stopped")
        self._assert_inheritance_triggers(self._conn)
        rows = list(
            self._conn.execute(
                "SELECT * FROM attempts WHERE batch_id = ? ORDER BY created_at, attempt_id",
                (parent_batch_id,),
            ).fetchall()
        )
        _, snapshot_hash, stats = self._build_expected_snapshot(meta, rows, expected=expected)
        if not hmac.compare_digest(snapshot_hash, str(record["source_snapshot_hash"])):
            raise AcceptanceLedgerError("parent snapshot hash mismatch")
        counts = stats["counts"]
        assert isinstance(counts, dict)
        if (
            int(stats["remaining_attempts"]) != int(record["inherited_attempts"])
            or int(stats["remaining_tokens"]) != int(record["inherited_tokens"])
            or int(counts[UNCERTAIN]) != int(record["uncertain_attempts_carried_as_consumed"])
        ):
            raise AcceptanceLedgerError("inheritance audit budget mismatch")
        if (
            self.policy.batch_attempt_limit != int(record["inherited_attempts"])
            or self.policy.batch_token_limit != int(record["inherited_tokens"])
            or self.policy.task_attempt_limit != expected.task_attempt_limit
            or self.policy.task_token_limit != expected.task_token_limit
            or self.policy.token_policy != ESTIMATED_AUTHORIZED
            or not self.policy.token_policy_authorized
        ):
            raise AcceptanceLedgerError("child batch budget mismatch")
        return record

    @classmethod
    def inherit_remaining_budget(
        cls,
        path: Path,
        *,
        parent_batch_id: str,
        child_batch_id: str,
    ) -> InheritanceResult:
        """Create one append-only child batch carrying the parent's residual budget.

        The source must be the fixed audited parent batch, stopped, with exact
        accounting. The uncertain reservation is carried as already consumed; it
        is never refunded, cleared or retried. A database UNIQUE constraint on
        ``child_batches.parent_batch_id`` / ``inheritance_audit.parent_batch_id``
        guarantees that a parent can be inherited at most once, even across
        processes and restarts.
        """
        expected = InheritanceExpectations()
        if _BATCH_ID_PATTERN.fullmatch(parent_batch_id) is None:
            raise AcceptanceLedgerError("parent_batch_id is invalid")
        if _BATCH_ID_PATTERN.fullmatch(child_batch_id) is None:
            raise AcceptanceLedgerError("child_batch_id is invalid")
        if parent_batch_id != APPROVED_PARENT_BATCH_ID:
            raise AcceptanceLedgerError("parent batch is not the approved inheritance source")
        if parent_batch_id == child_batch_id:
            raise AcceptanceLedgerError("child batch must differ from the parent")

        path = Path(path)
        if not path.exists() or path.stat().st_size == 0:
            raise AcceptanceLedgerError("acceptance ledger does not exist")
        connection = cls._connect(path)
        try:
            try:
                cls._ensure_inheritance_schema(connection)
                connection.execute("BEGIN IMMEDIATE")
            except sqlite3.DatabaseError as exc:
                raise AcceptanceLedgerError("inheritance could not lock the ledger") from exc
            try:
                meta = connection.execute("SELECT * FROM meta WHERE id = 1").fetchone()
                if meta is None:
                    raise AcceptanceLedgerError("acceptance ledger has no meta row")
                if int(meta["schema_version"]) != SCHEMA_VERSION:
                    raise AcceptanceLedgerError("acceptance ledger schema version mismatch")
                if str(meta["batch_id"]) != parent_batch_id:
                    raise AcceptanceLedgerError(
                        "parent batch not found or is not the primary batch"
                    )
                cls._assert_inheritance_triggers(connection)
                if str(meta["batch_status"]) != "stopped":
                    raise AcceptanceLedgerError("only a stopped batch can be inherited")
                if str(meta["token_policy"]) != ESTIMATED_AUTHORIZED or not bool(
                    meta["token_policy_authorized"]
                ):
                    raise AcceptanceLedgerError("parent batch token policy is not authorized")

                rows = list(
                    connection.execute(
                        "SELECT * FROM attempts WHERE batch_id = ? "
                        "ORDER BY created_at, attempt_id",
                        (parent_batch_id,),
                    ).fetchall()
                )
                _, snapshot_hash, stats = cls._build_expected_snapshot(
                    meta, rows, expected=expected
                )
                remaining_attempts = int(stats["remaining_attempts"])
                remaining_tokens = int(stats["remaining_tokens"])
                counts = stats["counts"]
                assert isinstance(counts, dict)

                if connection.execute(
                    "SELECT 1 FROM inheritance_audit "
                    "WHERE parent_batch_id = ? OR child_batch_id = ? LIMIT 1",
                    (parent_batch_id, child_batch_id),
                ).fetchone():
                    raise AcceptanceLedgerConflict("parent budget was already inherited")
                if connection.execute(
                    "SELECT 1 FROM child_batches "
                    "WHERE parent_batch_id = ? OR batch_id = ? LIMIT 1",
                    (parent_batch_id, child_batch_id),
                ).fetchone():
                    raise AcceptanceLedgerConflict("child batch identity is already used")
                if connection.execute(
                    "SELECT 1 FROM meta WHERE batch_id = ?", (child_batch_id,)
                ).fetchone():
                    raise AcceptanceLedgerConflict(
                        "child batch identity duplicates the primary batch"
                    )
                if int(
                    connection.execute(
                        "SELECT COUNT(*) AS n FROM attempts WHERE batch_id = ?",
                        (child_batch_id,),
                    ).fetchone()["n"]
                ):
                    raise AcceptanceLedgerConflict("child batch already owns attempts")

                child_policy = AcceptancePolicy(
                    batch_id=child_batch_id,
                    batch_attempt_limit=remaining_attempts,
                    batch_token_limit=remaining_tokens,
                    task_attempt_limit=expected.task_attempt_limit,
                    task_token_limit=expected.task_token_limit,
                    token_policy=ESTIMATED_AUTHORIZED,
                    token_policy_authorized=True,
                    schema_version=SCHEMA_VERSION,
                )
                child_policy.validate()
                now = _utc_now()
                cls._insert_inherited_child(
                    connection,
                    parent_batch_id=parent_batch_id,
                    policy=child_policy,
                    timestamp=now,
                )
                audit_id = cls._insert_inheritance_audit(
                    connection,
                    parent_batch_id=parent_batch_id,
                    child_batch_id=child_batch_id,
                    source_snapshot_hash=snapshot_hash,
                    inherited_attempts=remaining_attempts,
                    inherited_tokens=remaining_tokens,
                    uncertain_attempts_carried_as_consumed=counts[UNCERTAIN],
                    timestamp=now,
                )
                connection.commit()
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise AcceptanceLedgerConflict("parent budget was already inherited") from exc
            except sqlite3.DatabaseError as exc:
                connection.rollback()
                raise AcceptanceLedgerError("budget inheritance failed") from exc
            except BaseException:
                connection.rollback()
                raise
        finally:
            connection.close()
        return InheritanceResult(
            parent_batch_id=parent_batch_id,
            child_batch_id=child_batch_id,
            inherited_attempts=remaining_attempts,
            inherited_tokens=remaining_tokens,
            uncertain_attempts_carried_as_consumed=counts[UNCERTAIN],
            source_snapshot_hash=snapshot_hash,
            audit_id=audit_id,
        )

    @staticmethod
    def _insert_inherited_child(
        connection: sqlite3.Connection,
        *,
        parent_batch_id: str,
        policy: AcceptancePolicy,
        timestamp: str,
    ) -> None:
        connection.execute(
            "INSERT INTO child_batches ("
            "batch_id, parent_batch_id, schema_version, batch_status, stop_reason, "
            "token_policy, token_policy_authorized, batch_attempt_limit, "
            "task_attempt_limit, batch_token_limit, task_token_limit, "
            "blocked_attempts, created_at, updated_at"
            ") VALUES (?, ?, ?, 'open', NULL, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (
                policy.batch_id,
                parent_batch_id,
                policy.schema_version,
                policy.token_policy,
                int(policy.token_policy_authorized),
                policy.batch_attempt_limit,
                policy.task_attempt_limit,
                policy.batch_token_limit,
                policy.task_token_limit,
                timestamp,
                timestamp,
            ),
        )

    @staticmethod
    def _insert_inheritance_audit(
        connection: sqlite3.Connection,
        *,
        parent_batch_id: str,
        child_batch_id: str,
        source_snapshot_hash: str,
        inherited_attempts: int,
        inherited_tokens: int,
        uncertain_attempts_carried_as_consumed: int,
        timestamp: str,
    ) -> int:
        cursor = connection.execute(
            "INSERT INTO inheritance_audit ("
            "parent_batch_id, child_batch_id, source_snapshot_hash, "
            "inherited_attempts, inherited_tokens, "
            "uncertain_attempts_carried_as_consumed, inheritance_timestamp, "
            "inheritance_policy_version"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                parent_batch_id,
                child_batch_id,
                source_snapshot_hash,
                inherited_attempts,
                inherited_tokens,
                uncertain_attempts_carried_as_consumed,
                timestamp,
                INHERITANCE_POLICY_VERSION,
            ),
        )
        return int(cursor.lastrowid)

    # ------------------------------------------------------------- metrics
    def metrics(self) -> LedgerMetrics:
        connection = self._conn
        meta = self._batch_meta()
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
        if self.is_inherited:
            self.verify_inheritance()
        if self._is_sealed(self.policy.batch_id):
            raise AcceptanceBudgetRejected("acceptance batch is sealed by budget inheritance")
        meta = self._batch_meta()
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
