"""
The registry of the formats that another program or the database sees.
A format is a constant in an enum: a `StrEnum`
for text, an `IntEnum` for numbers. The value of a member is the promise to
that program; the name of a member is internal.

    @wire("queue")
    class State(StrEnum):
        CREATED = "CREATED"

`tests/ci/test_wire_surface.py` keeps the names and values of every
registered enum as a snapshot (`tests/ci/wire_surface.json`): a change fails
the test until the snapshot is updated on purpose.
"""

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TypeVar

E = TypeVar("E", bound=type[Enum])


@dataclass(frozen=True)
class WireEnum:
    area: str
    cls: type[Enum]
    literals: bool
    file: str = ""
    lines: tuple[int, int] = (0, 0)


REGISTRY: list[WireEnum] = []


def wire(area: str, *, literals: bool = False) -> Callable[[E], E]:
    """Register an enum as a wire format of `area`. With `literals=True` a
    test also refuses the text value of a member written as a literal in
    another place of the package."""

    def register(cls: E) -> E:
        file, lines = "", (0, 0)
        if literals:
            # where the enum is written, found now: later the module of a
            # public class is renamed to its public home
            try:
                source, start = inspect.getsourcelines(cls)
                file = inspect.getsourcefile(cls) or ""
                lines = (start, start + len(source))
            except (OSError, TypeError):
                # no source (a zipped or compiled install): the test that
                # uses the place runs from a checkout, where it exists
                pass
        REGISTRY.append(WireEnum(area, cls, literals, file, lines))
        return cls

    return register
