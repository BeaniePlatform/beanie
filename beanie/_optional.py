"""
Optional libraries: one table and one function.

`OPTIONAL` says which extra of Beanie brings each library (the name you
import). `require("starlette")` imports the library, and when it is not
installed raises `MissingDependencyError` that names the extra and the command
to install it. Put the call first in the package that needs the library: every
module under it is guarded then, because Python imports the package first.
"""

from __future__ import annotations

import importlib
from types import ModuleType

from beanie.exceptions import MissingDependencyError

# the library (as it is imported) -> the extra that installs it
OPTIONAL: dict[str, str] = {
    "aiomcache": "cache-memcached",
    "anyio": "mcp",
    "authlib": "auth-oauth",
    "cryptography": "admin",
    "docker": "notebook",
    "fastapi": "admin",
    "httpx2": "admin",
    "jinja2": "admin",
    "joserfc": "auth-jwt",
    "markupsafe": "admin",
    "mcp": "mcp",
    "multipart": "admin",
    "pandas": "pandas",
    "polars": "polars",
    "pyarrow": "arrow",
    "pydantic_ai": "admin-chat",
    "python_multipart": "admin",
    "redis": "cache-redis",
    "resvg_py": "charts",
    "starlette": "admin",
    "strawberry": "graphql",
    "uvicorn": "admin",
    "valkey": "cache-valkey",
    "webauthn": "auth-passkeys",
}


def pip_command(requirement: str, *, upgrade: bool = False) -> str:
    """The one text of an install line: `requirement` is what pip is asked
    for (`beanie-core>=0.2,<0.3`, `beanie[admin]`)."""
    return f"pip install {'-U ' if upgrade else ''}'{requirement}'"


def install_command(extra: str, package: str = "beanie") -> str:
    """The command that installs an extra of `package` (Beanie itself, or a
    package that Beanie builds on, such as `pydantic-ai-slim`)."""
    return pip_command(f"{package}[{extra}]")


def not_installed(library: str, extra: str) -> MissingDependencyError:
    """The one error for a library that is not installed."""
    command = install_command(extra)
    return MissingDependencyError(
        f"the package {library} is not installed: {command}",
        hint=f"Run: {command}.",
    )


def missing(
    error: ModuleNotFoundError,
    *,
    extra: str | None = None,
    package: str | tuple[str, ...] | None = None,
) -> BaseException:
    """
    The error to raise for a module that was not found at an import: a
    `MissingDependencyError` that names the extra when the library itself is
    missing, else the error itself (any other missing module, and a part of an
    installed library, is a real problem and keeps its own message).

    The library is a row of the table (`extra` names another extra than the
    row), or the `package` that the caller guards when it has no row (a
    library of a provider, with its `extra`; a tuple when the imports of the
    try block can fail on more than one). A namespace above the package
    (`google` for `google.auth`) counts as the package itself.

        try:
            from starlette.routing import Route
        except ModuleNotFoundError as error:
            raise missing(error) from error

    Put the `try` around the imports of the package that needs the library
    (in its `__init__`): every module under it is guarded then, because
    Python imports the package first.
    """
    name = error.name or ""
    if package is None:
        wanted = OPTIONAL.get(name) and (extra or OPTIONAL[name])
        return error if wanted is None else not_installed(name, wanted)
    for library in (package,) if isinstance(package, str) else package:
        if (
            extra
            and name
            and (name == library or library.startswith(name + "."))
        ):
            return not_installed(library, extra)
    return error


def require(package: str, *, extra: str | None = None) -> ModuleType:
    """
    The library, imported by a call. When it is not installed:
    `MissingDependencyError` with the extra to install (`extra`, or the row of
    the table). Another module that is missing inside the library keeps its
    own error.
    """
    name = package.split(".")[0]
    wanted = extra or OPTIONAL.get(name)
    if wanted is None:
        raise LookupError(
            f"{name!r} has no row in beanie._optional.OPTIONAL and no extra "
            "was given"
        )
    try:
        return importlib.import_module(package)
    except ModuleNotFoundError as error:
        if error.name != name:  # a part of the library: its own error
            raise
        raise not_installed(name, wanted) from error
