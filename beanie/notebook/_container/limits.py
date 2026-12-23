"""The limits of a notebook container and the rule that caps a request."""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Any

from beanie._numbers import number_of
from beanie.exceptions import ContainerError


@dataclass(frozen=True)
class Limits:
    """
    Numbers that bound a container or the runner. A field that is `None` is
    not set: a request leaves it to the runner, a runner config leaves it to
    `DEFAULTS`.
    """

    memory_mb: int | None = None
    cpus: float | None = None
    work_mb: int | None = None
    tmp_mb: int | None = None
    pids: int | None = None
    cell_seconds: float | None = None
    idle_seconds: float | None = None
    age_seconds: float | None = None
    per_person: int | None = None  # notebooks (kernels) of one person
    total: int | None = None  # people with a container on the runner

    def over(self, base: Limits) -> Limits:
        """This one, with the fields it does not set taken from `base`."""
        return replace(
            self,
            **{
                f.name: getattr(base, f.name)
                for f in fields(self)
                if getattr(self, f.name) is None
            },
        )


DEFAULTS = Limits(
    memory_mb=1024,
    cpus=1.0,
    work_mb=256,
    tmp_mb=64,
    pids=128,
    cell_seconds=600,
    idle_seconds=1800,
    age_seconds=8 * 3600,
    per_person=5,
    total=20,
)

_HINTS = {
    "memory_mb": "megabytes of memory, for example 512",
    "cpus": "a number of CPUs, for example 0.5",
    "work_mb": "megabytes of work disk, for example 64",
    "tmp_mb": "megabytes of /tmp, for example 16",
    "pids": "a number of processes, for example 64",
    "cell_seconds": "seconds a cell may run, for example 60",
    "idle_seconds": "seconds of idle time, for example 600",
    "age_seconds": "seconds a session may live, for example 3600",
    "per_person": "a number of notebooks, for example 3",
    "total": "a number of containers, for example 5",
}


_INTEGER_LIMITS = frozenset(
    {"memory_mb", "work_mb", "tmp_mb", "pids", "per_person", "total"}
)


def validate_limit(
    name: str, value: Any, *, code: str = "limit"
) -> int | float:
    """Validate one container limit value: integer fields require a whole
    number >= 1; float fields require a finite number > 0."""
    if name in _INTEGER_LIMITS:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or number_of(value) is None
            or value < 1
        ):
            raise ContainerError(
                f"the limit {name} must be a whole number above zero, got {value}",
                code,
                hint=f"Give {_HINTS[name]}, or leave it out.",
            )
        return value
    parsed = number_of(value)
    if not isinstance(value, int | float) or parsed is None or parsed <= 0:
        raise ContainerError(
            f"the limit {name} must be a number above zero, got {value}",
            code,
            hint=f"Give {_HINTS[name]}, or leave it out.",
        )
    return parsed


@dataclass(frozen=True)
class ResolvedLimits:
    """Container limits after `capped`: every field is guaranteed set and positive."""

    memory_mb: int
    cpus: float
    work_mb: int
    tmp_mb: int
    pids: int
    cell_seconds: float
    idle_seconds: float
    age_seconds: float
    per_person: int
    total: int


def capped(
    asked: Limits | None, defaults: Limits, caps: Limits
) -> ResolvedLimits:
    """
    The limits a container gets. A number the request leaves out takes the
    default; a number past the cap is cut to the cap (a request can lower a
    limit, never raise it past the runner's cap); zero or less is refused.
    A cap or a default the runner leaves out is the built-in one.
    """
    asked = asked or Limits()
    values: dict[str, Any] = {}
    for f in fields(Limits):
        name = f.name
        base = getattr(DEFAULTS, name)
        value = getattr(asked, name)
        if value is None:
            value = getattr(defaults, name)
        if value is None:
            value = base
        checked_value = validate_limit(name, value)
        cap = getattr(caps, name)
        if cap is None:
            cap = base
        checked_cap = validate_limit(name, cap)
        values[name] = min(checked_value, checked_cap)
    return ResolvedLimits(**values)
