"""Application error types mapped to the API.md error-code envelope."""

from __future__ import annotations


class AppError(Exception):
    """Base class for expected, client-visible application errors."""

    status_code: int = 500
    code: int = 50001
    message: str = "Internal server error"

    def __init__(
        self, message: str | None = None, *, details: dict[str, object] | None = None
    ) -> None:
        self.message = message or self.__class__.message
        self.details = details
        super().__init__(self.message)


class InvalidRequestError(AppError):
    status_code = 400
    code = 40001
    message = "Invalid request parameters"


class AuthenticationError(AppError):
    status_code = 401
    code = 40101
    message = "Authentication required"


class TokenExpiredError(AppError):
    status_code = 401
    code = 40102
    message = "Token has expired"


class InvalidTokenError(AppError):
    status_code = 401
    code = 40103
    message = "Invalid token"


class RefreshTokenExpiredError(AppError):
    status_code = 401
    code = 40104
    message = "Refresh token has expired"


class AccountLockedError(AppError):
    status_code = 403
    code = 40105
    message = "Account is locked"


class InvalidCredentialsError(AppError):
    status_code = 401
    code = 40106
    message = "Incorrect email or password"


class TokenReuseDetectedError(AppError):
    status_code = 401
    code = 40103
    message = "Token reuse detected"


class PermissionDeniedError(AppError):
    status_code = 403
    code = 40301
    message = "Access denied"


class RegistrationDisabledError(AppError):
    status_code = 403
    code = 40302
    message = "Public registration is disabled"


class NotFoundError(AppError):
    status_code = 404
    code = 40401
    message = "Resource not found"


class ConflictError(AppError):
    status_code = 409
    code = 40901
    message = "Resource already exists"


class InvalidStateError(AppError):
    status_code = 409
    code = 40902
    message = "Operation not allowed in current state"


class IdempotencyConflictError(AppError):
    status_code = 409
    code = 40904
    message = "Idempotency key reused with a different request"


class TaskDeletedError(AppError):
    status_code = 409
    code = 40905
    message = "Task was deleted"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.__class__.message)


class ValidationAppError(AppError):
    status_code = 422
    code = 42201
    message = "Validation failed"


class RateLimitedError(AppError):
    status_code = 429
    code = 42901
    message = "Too many requests"


class LeaseConflictError(AppError):
    status_code = 409
    code = 40903
    message = "Execution lease conflict"


class TaskConcurrencyLimitError(AppError):
    status_code = 429
    code = 42902
    message = "Concurrent task limit exceeded"


class UserPendingLimitError(AppError):
    status_code = 429
    code = 42903
    message = "Pending task limit exceeded"


class GlobalPendingLimitError(AppError):
    status_code = 429
    code = 42904
    message = "Global pending task limit exceeded"


class ServiceUnavailableError(AppError):
    status_code = 503
    code = 50301
    message = "Service temporarily unavailable"
