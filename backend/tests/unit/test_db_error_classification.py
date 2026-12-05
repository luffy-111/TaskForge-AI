"""Batch 03-B-D-R2-FIX: trusted SQLSTATE and strict transient classification."""

from __future__ import annotations

import asyncio

import asyncpg
import psycopg
import pytest
from sqlalchemy.exc import (
    IntegrityError,
    InterfaceError,
    OperationalError,
    ProgrammingError,
)
from sqlalchemy.exc import (
    TimeoutError as SQLAlchemyTimeoutError,
)

from app.core.db_errors import (
    extract_sqlstate,
    is_connection_unavailable,
    is_transient_database_error,
)

_PSYCOPG_SQLSTATES = (
    (psycopg.errors.LockNotAvailable, "55P03"),
    (psycopg.errors.QueryCanceled, "57014"),
    (psycopg.errors.DeadlockDetected, "40P01"),
    (psycopg.errors.TooManyConnections, "53300"),
    (psycopg.errors.AdminShutdown, "57P01"),
    (psycopg.errors.CrashShutdown, "57P02"),
    (psycopg.errors.CannotConnectNow, "57P03"),
    (psycopg.errors.ConnectionFailure, "08006"),
    (psycopg.errors.ConnectionDoesNotExist, "08003"),
)

_ASYNCPG_SQLSTATES = (
    (asyncpg.exceptions.LockNotAvailableError, "55P03"),
    (asyncpg.exceptions.QueryCanceledError, "57014"),
    (asyncpg.exceptions.DeadlockDetectedError, "40P01"),
    (asyncpg.exceptions.ConnectionDoesNotExistError, "08003"),
)


class FakeAppError(RuntimeError):
    """Application error that deliberately imitates a database attribute."""

    def __init__(self, *, sqlstate: str | None = None, pgcode: str | None = None) -> None:
        super().__init__("application failure")
        if sqlstate is not None:
            self.sqlstate = sqlstate
        if pgcode is not None:
            self.pgcode = pgcode


class FakeWrapper(RuntimeError):
    """Arbitrary exception whose ``orig`` must not be trusted."""

    def __init__(self, orig: BaseException) -> None:
        super().__init__("application wrapper")
        self.orig = orig


class BadSqlstate(psycopg.Error):
    sqlstate = "55P0"


class NonStringSqlstate(psycopg.Error):
    sqlstate = 55003


class PgcodeState(psycopg.Error):
    sqlstate = None
    pgcode = "55P03"


def _psycopg_error(exc_type: type[psycopg.Error]) -> psycopg.Error:
    return exc_type("driver error")


def _asyncpg_error(exc_type: type[asyncpg.PostgresError]) -> asyncpg.PostgresError:
    return exc_type("driver error")


def _wrapped(exc_type: type[Exception], orig: BaseException) -> Exception:
    return exc_type("SELECT 1", {}, orig)


@pytest.mark.parametrize(("exc_type", "sqlstate"), _PSYCOPG_SQLSTATES)
def test_real_psycopg_sqlstates_are_transient(exc_type: type[psycopg.Error], sqlstate: str) -> None:
    exc = _psycopg_error(exc_type)
    assert extract_sqlstate(exc) == sqlstate
    assert is_transient_database_error(exc) is True
    assert is_connection_unavailable(exc) is True


@pytest.mark.parametrize(("exc_type", "sqlstate"), _ASYNCPG_SQLSTATES)
def test_real_asyncpg_sqlstates_are_transient(
    exc_type: type[asyncpg.PostgresError], sqlstate: str
) -> None:
    exc = _asyncpg_error(exc_type)
    assert extract_sqlstate(exc) == sqlstate
    assert is_transient_database_error(exc) is True
    assert is_connection_unavailable(exc) is True


@pytest.mark.parametrize(("exc_type", "sqlstate"), _PSYCOPG_SQLSTATES)
def test_sqlalchemy_wrapping_real_psycopg_error_is_transient(
    exc_type: type[psycopg.Error], sqlstate: str
) -> None:
    exc = _wrapped(OperationalError, _psycopg_error(exc_type))
    assert extract_sqlstate(exc) == sqlstate
    assert is_transient_database_error(exc) is True
    assert is_connection_unavailable(exc) is True


@pytest.mark.parametrize(("exc_type", "sqlstate"), _ASYNCPG_SQLSTATES)
def test_sqlalchemy_wrapping_real_asyncpg_error_is_transient(
    exc_type: type[asyncpg.PostgresError], sqlstate: str
) -> None:
    exc = _wrapped(InterfaceError, _asyncpg_error(exc_type))
    assert extract_sqlstate(exc) == sqlstate
    assert is_transient_database_error(exc) is True
    assert is_connection_unavailable(exc) is True


@pytest.mark.parametrize("attribute", ["sqlstate", "pgcode"])
def test_runtime_error_with_fake_database_attribute_is_not_transient(
    attribute: str,
) -> None:
    exc = RuntimeError("application failure")
    setattr(exc, attribute, "55P03")
    assert extract_sqlstate(exc) is None
    assert is_transient_database_error(exc) is False
    assert is_connection_unavailable(exc) is False


@pytest.mark.parametrize("attribute", ["sqlstate", "pgcode"])
def test_custom_application_error_with_fake_database_attribute_is_not_transient(
    attribute: str,
) -> None:
    exc = FakeAppError(**{attribute: "55P03"})
    assert extract_sqlstate(exc) is None
    assert is_transient_database_error(exc) is False
    assert is_connection_unavailable(exc) is False


@pytest.mark.parametrize("attribute", ["sqlstate", "pgcode"])
def test_dbapi_error_wrapping_fake_application_state_is_not_transient(
    attribute: str,
) -> None:
    exc = _wrapped(OperationalError, FakeAppError(**{attribute: "55P03"}))
    assert extract_sqlstate(exc) is None
    assert is_transient_database_error(exc) is False
    assert is_connection_unavailable(exc) is False


def test_arbitrary_exception_orig_is_not_followed() -> None:
    exc = FakeWrapper(_psycopg_error(psycopg.errors.LockNotAvailable))
    assert extract_sqlstate(exc) is None
    assert is_transient_database_error(exc) is False
    assert is_connection_unavailable(exc) is False


def test_runtime_error_from_fake_application_error_is_not_transient() -> None:
    try:
        try:
            raise FakeAppError(sqlstate="55P03")
        except FakeAppError as cause:
            raise RuntimeError("application failure") from cause
    except RuntimeError as exc:
        assert exc.__cause__ is not None
        assert extract_sqlstate(exc) is None
        assert is_transient_database_error(exc) is False
        assert is_connection_unavailable(exc) is False


def test_runtime_error_from_real_psycopg_error_is_transient() -> None:
    try:
        try:
            raise _psycopg_error(psycopg.errors.LockNotAvailable)
        except psycopg.errors.LockNotAvailable as cause:
            raise RuntimeError("wrapped database failure") from cause
    except RuntimeError as exc:
        assert extract_sqlstate(exc) == "55P03"
        assert is_transient_database_error(exc) is True
        assert is_connection_unavailable(exc) is True


def test_runtime_error_from_real_asyncpg_error_is_transient() -> None:
    try:
        try:
            raise _asyncpg_error(asyncpg.exceptions.QueryCanceledError)
        except asyncpg.exceptions.QueryCanceledError as cause:
            raise RuntimeError("wrapped database failure") from cause
    except RuntimeError as exc:
        assert extract_sqlstate(exc) == "57014"
        assert is_transient_database_error(exc) is True
        assert is_connection_unavailable(exc) is True


@pytest.mark.parametrize("exc_type", [OperationalError, InterfaceError])
def test_bare_operational_and_interface_errors_are_not_transient(
    exc_type: type[Exception],
) -> None:
    exc = _wrapped(exc_type, Exception("driver error"))
    assert extract_sqlstate(exc) is None
    assert is_transient_database_error(exc) is False
    assert is_connection_unavailable(exc) is False


@pytest.mark.parametrize("exc_type", [OperationalError, InterfaceError])
def test_connection_invalidated_flag_is_independent_evidence(
    exc_type: type[Exception],
) -> None:
    exc = exc_type(
        "SELECT 1",
        {},
        Exception("connection is closed"),
        connection_invalidated=True,
    )
    assert is_transient_database_error(exc) is True
    assert is_connection_unavailable(exc) is True


@pytest.mark.parametrize(
    ("exc_type", "orig_type"),
    [
        (IntegrityError, psycopg.errors.UniqueViolation),
        (ProgrammingError, psycopg.errors.SyntaxError),
    ],
)
def test_non_resource_trusted_sqlstate_is_not_transient(
    exc_type: type[Exception], orig_type: type[psycopg.Error]
) -> None:
    exc = _wrapped(exc_type, _psycopg_error(orig_type))
    assert is_transient_database_error(exc) is False
    assert is_connection_unavailable(exc) is False


def test_unlisted_trusted_sqlstate_is_not_transient() -> None:
    exc = _psycopg_error(psycopg.errors.InvalidSqlStatementName)
    assert extract_sqlstate(exc) == "26000"
    assert is_transient_database_error(exc) is False
    assert is_connection_unavailable(exc) is False


def test_malformed_trusted_sqlstate_is_not_transient() -> None:
    exc = _psycopg_error(BadSqlstate)
    assert extract_sqlstate(exc) is None
    assert is_transient_database_error(exc) is False


def test_non_string_trusted_sqlstate_is_not_transient() -> None:
    exc = _psycopg_error(NonStringSqlstate)
    assert extract_sqlstate(exc) is None
    assert is_transient_database_error(exc) is False


def test_trusted_pgcode_alias_is_accepted() -> None:
    exc = _psycopg_error(PgcodeState)
    assert extract_sqlstate(exc) == "55P03"
    assert is_transient_database_error(exc) is True


def test_application_value_error_with_trusted_context_is_not_transient() -> None:
    try:
        try:
            raise _psycopg_error(psycopg.errors.LockNotAvailable)
        except psycopg.errors.LockNotAvailable:
            raise ValueError("application bug") from None
    except ValueError as exc:
        assert exc.__context__ is not None
        assert is_transient_database_error(exc) is False
        assert is_connection_unavailable(exc) is False


def test_pool_timeout_is_transient() -> None:
    assert is_transient_database_error(SQLAlchemyTimeoutError("pool exhausted")) is True


def test_builtin_socket_timeout_is_transient() -> None:
    assert is_transient_database_error(TimeoutError("socket read timed out")) is True
    assert is_connection_unavailable(TimeoutError("socket read timed out")) is True


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionRefusedError(111, "Connection refused"),
        ConnectionResetError(104, "Connection reset"),
        BrokenPipeError(32, "Broken pipe"),
    ],
)
def test_socket_connection_errors_are_transient(exc: ConnectionError) -> None:
    assert is_transient_database_error(exc) is True
    assert is_connection_unavailable(exc) is True


def test_cancelled_error_is_not_classified_and_propagates() -> None:
    with pytest.raises(asyncio.CancelledError):
        try:
            raise asyncio.CancelledError()
        except asyncio.CancelledError:
            assert is_transient_database_error(asyncio.CancelledError()) is False
            raise


@pytest.mark.parametrize("exc_type", [TypeError, AttributeError, AssertionError])
def test_program_errors_are_not_transient(exc_type: type[Exception]) -> None:
    exc = exc_type("program failure")
    assert extract_sqlstate(exc) is None
    assert is_transient_database_error(exc) is False
    assert is_connection_unavailable(exc) is False


def test_arbitrary_oserror_is_not_transient() -> None:
    assert is_transient_database_error(OSError("disk full")) is False
