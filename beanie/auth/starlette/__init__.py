"""Starlette: a backend for the standard middleware, `requires` and `acan`,
and the handlers that answer the errors of Beanie
(`add_beanie_error_handlers`). Install with `pip install "beanie[auth-starlette]"`."""

from beanie._optional import missing

try:
    from beanie.auth.starlette._backend import (
        AuthUser,
        Credentials,
        StarletteBackend,
        acan,
        on_error,
        requires,
    )
    from beanie.auth.starlette._errors import add_beanie_error_handlers
except ModuleNotFoundError as error:
    raise missing(error, extra="auth-starlette") from error

__all__ = [
    "AuthUser",
    "Credentials",
    "StarletteBackend",
    "acan",
    "add_beanie_error_handlers",
    "on_error",
    "requires",
]

# defined in a private file; it counts as public by the package path, so
# `__module__` is the package, as in `beanie.fastapi`
add_beanie_error_handlers.__module__ = __name__
