"""Starlette-specific auth errors that also inherit Starlette's AuthenticationError."""

from beanie._optional import missing
from beanie.exceptions._auth import CSRFError

try:
    from starlette.authentication import AuthenticationError
except ModuleNotFoundError as error:
    raise missing(error, extra="auth-starlette") from error


class CSRFRejectedError(CSRFError, AuthenticationError):
    """
    `CSRFError` raised by `StarletteBackend`. Starlette's
    `AuthenticationMiddleware` catches `AuthenticationError`; users and
    `on_error` catch `CSRFError`.
    """
