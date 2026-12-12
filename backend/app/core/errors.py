# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/core/errors.py)
#   Purpose   : Application exception hierarchy mapped to HTTP status codes
#               (400/401/403/404/409/429/502).
#   Data flow : all flows
#   Input     : -
#   Output    : AppError subclasses -> JSON error responses
#   Used by   : services, API, security
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class PermissionDeniedError(AppError):
    status_code = 403
    code = "forbidden"


class AuthenticationError(AppError):
    status_code = 401
    code = "unauthenticated"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class RateLimitedError(AppError):
    status_code = 429
    code = "rate_limited"


class UpstreamError(AppError):
    status_code = 502
    code = "upstream_error"
