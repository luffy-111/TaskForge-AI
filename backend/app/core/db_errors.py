"""Bounded database error classification (Batch 03-B-D).

This module separates *resource/contention* failures from application or
integrity failures. It never inspects or logs SQL text, parameters, credentials
or driver messages. Classification is based on the exception type and the
PostgreSQL SQLSTATE exposed by a trusted driver exception (psycopg/asyncpg) or
by SQLAlchemy's ``DBAPIError.orig`` wrapper. An arbitrary exception attribute
named ``sqlstate`` or ``pgcode`` is not trusted.

A transient database failure is not evidence that an execution lease was lost.
Callers must keep the authoritative PostgreSQL state and use the existing
lease/Recovery path instead of fabricating a terminal task state.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from importlib import import_module

from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import (
    TimeoutError as SQLAlchemyTimeoutError,
)

# SQLSTATE classes / values treated as transient infrastructure contention.
LOCK_NOT_AVAILABLE = "55P03"
QUERY_CANCELED = "57014"
DEADLOCK_DETECTED = "40P01"
TOO_MANY_CONNECTIONS = "53300"
ADMIN_SHUTDOWN = "57P01"
CRASH_SHUTDOWN = "57P02"
CANNOT_CONNECT_NOW = "57P03"
_CONNECTION_CLASS_PREFIX = "08"
_TRANSIENT_SQLSTATES = frozenset(
    {
        LOCK_NOT_AVAILABLE,
        QUERY_CANCELED,
        DEADLOCK_DETECTED,
        TOO_MANY_CONNECTIONS,
        ADMIN_SHUTDOWN,
        CRASH_SHUTDOWN,
        CANNOT_CONNECT_NOW,
    }
)
_SQLSTATE_PATTERN = re.compile(r"^[0-9A-Z]{5}$")


def _load_trusted_database_exception_types() -> tuple[type[BaseException], ...]:
    """Load real DBAPI exception bases without making an optional driver mandatory.

    SQLSTATE is only meaningful on a driver exception. Importing the modules is
    safe here (no connection is opened); a missing optional driver simply means
    that driver's exceptions cannot be trusted in this process.
    """
    trusted: list[type[BaseException]] = []
    for module_name, class_name in (
        ("psycopg", "Error"),
        ("asyncpg", "PostgresError"),
    ):
        try:
            module = import_module(module_name)
        except ImportError:
            continue
        candidate = getattr(module, class_name, None)
        if isinstance(candidate, type) and issubclass(candidate, BaseException):
            trusted.append(candidate)
    return tuple(trusted)


# psycopg is a required dependency; asyncpg is also part of the runtime stack.
# Both are loaded defensively so an environment with one optional driver does
# not fail to import the application.
_TRUSTED_DATABASE_EXCEPTIONS = _load_trusted_database_exception_types()


def _trusted_sqlstate(exc: BaseException) -> str | None:
    """Return SQLSTATE only when it is exposed by a real driver exception."""
    if not _TRUSTED_DATABASE_EXCEPTIONS or not isinstance(exc, _TRUSTED_DATABASE_EXCEPTIONS):
        return None
    for attribute in ("sqlstate", "pgcode"):
        value = getattr(exc, attribute, None)
        if isinstance(value, str) and _SQLSTATE_PATTERN.fullmatch(value):
            return value
    return None


def exception_chain(
    exc: BaseException, *, include_context: bool = False
) -> Iterator[BaseException]:
    """Walk ``orig``/``__cause__``/``__context__`` without unbounded recursion.

    ``__context__`` is excluded by default. An application exception raised while
    handling a database error must not inherit the database error's transient
    classification merely because Python set implicit context chaining. Explicit
    ``raise ... from`` (``__cause__``) and SQLAlchemy ``DBAPIError.orig`` links are
    followed; an arbitrary exception's ``orig`` attribute is not.
    """
    pending: list[BaseException | None] = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.append(current.__cause__)
        if isinstance(current, DBAPIError):
            pending.append(current.orig)
        if include_context:
            pending.append(current.__context__)


def extract_sqlstate(exc: BaseException) -> str | None:
    for current in exception_chain(exc):
        state = _trusted_sqlstate(current)
        if state is not None:
            return state
    return None


def is_pool_timeout(exc: BaseException) -> bool:
    """SQLAlchemy's pool checkout timeout (not a PostgreSQL statement timeout)."""
    return isinstance(exc, SQLAlchemyTimeoutError)


def is_lock_timeout(exc: BaseException) -> bool:
    return extract_sqlstate(exc) == LOCK_NOT_AVAILABLE


def is_statement_canceled(exc: BaseException) -> bool:
    """SQLSTATE 57014. It can be statement_timeout or another query cancellation."""
    return extract_sqlstate(exc) == QUERY_CANCELED


def is_deadlock(exc: BaseException) -> bool:
    return extract_sqlstate(exc) == DEADLOCK_DETECTED


def is_connection_unavailable(exc: BaseException) -> bool:
    """True for SQLSTATE, timeout, connection-invalidation, or socket evidence."""
    for current in exception_chain(exc):
        state = extract_sqlstate(current)
        if state is not None and (
            state.startswith(_CONNECTION_CLASS_PREFIX) or state in _TRANSIENT_SQLSTATES
        ):
            return True
        # A built-in timeout from a database socket operation is a transient
        # infrastructure wait. SQLAlchemy's pool TimeoutError is handled above.
        if isinstance(current, TimeoutError):
            return True
        # SQLAlchemy sets this only when the dialect's is_disconnect() check
        # confirmed that the connection is no longer usable. The exception type
        # alone is deliberately not sufficient.
        if isinstance(current, DBAPIError) and bool(
            getattr(current, "connection_invalidated", False)
        ):
            return True
        # asyncpg can raise the operating-system connection errors directly
        # when it cannot establish a socket (for example ConnectionRefusedError).
        # These are explicit connection failures, not arbitrary OSError values.
        if isinstance(current, ConnectionError):
            return True
    return False


def is_contention_error(exc: BaseException) -> bool:
    """A lock/statement/deadlock wait that is safe to treat as a failed attempt."""
    return is_lock_timeout(exc) or is_statement_canceled(exc) or is_deadlock(exc)


def is_transient_database_error(exc: BaseException) -> bool:
    """True only for database failures with explicit infrastructure evidence.

    Recognised evidence is a pool checkout timeout, a built-in socket/operation
    timeout, a listed contention SQLSTATE, a SQLSTATE from a trusted DBAPI driver
    exception, SQLAlchemy's ``connection_invalidated`` flag (set only after the
    dialect's disconnect check), or an asyncpg socket ``ConnectionError``. A bare
    ``OperationalError``/``InterfaceError`` type is not evidence by itself, and
    implicit ``__context__`` chains are not followed.
    """
    for current in exception_chain(exc):
        if is_pool_timeout(current) or is_contention_error(current):
            return True
        # Built-in TimeoutError is a socket/operation timeout, not a program
        # integrity failure. It is distinct from SQLAlchemy's pool timeout.
        if isinstance(current, TimeoutError):
            return True
        state = extract_sqlstate(current)
        if state is not None and (
            state.startswith(_CONNECTION_CLASS_PREFIX) or state in _TRANSIENT_SQLSTATES
        ):
            return True
        if isinstance(current, DBAPIError) and bool(
            getattr(current, "connection_invalidated", False)
        ):
            return True
        if isinstance(current, ConnectionError):
            return True
    return False


def database_error_label(exc: BaseException) -> str:
    """Short, non-secret label for logs/metrics."""
    if is_pool_timeout(exc):
        return "pool_timeout"
    state = extract_sqlstate(exc)
    if state is not None:
        return f"sqlstate:{state}"
    return type(exc).__name__


__all__ = [
    "database_error_label",
    "exception_chain",
    "extract_sqlstate",
    "is_connection_unavailable",
    "is_contention_error",
    "is_deadlock",
    "is_lock_timeout",
    "is_pool_timeout",
    "is_statement_canceled",
    "is_transient_database_error",
]
