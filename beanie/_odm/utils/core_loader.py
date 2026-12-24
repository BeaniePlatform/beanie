"""Loading the native package `beanie-core` and checking that it is the
version this Beanie was written for.

The wheel and Beanie are released separately but call each other through a
fixed set of functions, so a missing or mismatched wheel must fail at import
with a clear message, not later with an AttributeError in the middle of a
query. beanie-core is required: there is no other implementation.
"""

import re
from typing import Any

from beanie._optional import pip_command
from beanie.exceptions import MissingDependencyError

# The beanie-core release this Beanie needs: major.minor.patch of
# rust/Cargo.toml. Before 1.0 every minor release may break the interface,
# so the minor must be equal; from 1.0 on the major must be equal and the
# minor at least this one. The patch counts too: the arguments of the native
# calls can change in a patch (the Python side passes them by position), so
# a core older than this patch is refused at import.
CORE_REQUIRES = (0, 9, 10)


def _pip_spec(required: tuple[int, int, int]) -> str:
    major, minor, patch = required
    if major == 0:
        return f">=0.{minor}.{patch},<0.{minor + 1}"
    return f">={major}.{minor}.{patch},<{major + 1}"


def _wrong_version(
    found: str, required: tuple[int, int, int]
) -> MissingDependencyError:
    spec = _pip_spec(required)
    command = pip_command(f"beanie-core{spec}", upgrade=True)
    return MissingDependencyError(
        f"beanie-core {found} is installed but this Beanie needs "
        f"beanie-core {'.'.join(map(str, required))} ({spec}). "
        f"Install the matching one: {command}",
        hint=f"Run: {command}.",
    )


def check_core_version(
    version: str, required: tuple[int, int, int] = CORE_REQUIRES
) -> None:
    """Raise ImportError when `version` cannot serve a Beanie that needs
    `required`."""
    match = re.match(r"(\d+)\.(\d+)(?:\.(\d+))?", version)
    if match is None:
        raise _wrong_version(version, required)
    major, minor, patch = (int(part or 0) for part in match.groups())
    if major != required[0]:
        raise _wrong_version(version, required)
    if major == 0 and minor != required[1]:
        raise _wrong_version(version, required)
    if (minor, patch) < required[1:]:
        raise _wrong_version(version, required)


def load_core() -> Any:
    """The `beanie_core` module. Beanie cannot work without it: when it is
    not installed, or of the wrong version, this raises ImportError that
    says what to install."""
    command = pip_command(f"beanie-core{_pip_spec(CORE_REQUIRES)}")
    try:
        import beanie_core as module
    except ImportError as error:
        raise MissingDependencyError(
            "Beanie needs the native package beanie-core and it is "
            f"missing: {command}",
            hint=f"Install it: {command}.",
        ) from error
    version = getattr(module, "__version__", None)
    if version is None:
        upgrade = pip_command(
            f"beanie-core{_pip_spec(CORE_REQUIRES)}", upgrade=True
        )
        raise MissingDependencyError(
            "beanie-core is installed but reports no version, it is too old "
            f"for this Beanie: {upgrade}",
            hint=f"Update it: {upgrade}.",
        )
    check_core_version(version)
    return module
