"""A value that must be there, checked in a way that `python -O` keeps."""

from typing import TypeVar

from beanie.exceptions import StateError

T = TypeVar("T")


def present(value: T | None, what: str) -> T:
    """`value`, or a `StateError` that says what was missing. It replaces
    `assert value is not None`, which is removed under `python -O` and gives
    no text."""
    if value is None:
        raise StateError(
            f"{what} is not set. This is the state of the query or of the "
            "model, not your input: call init_beanie() before the first "
            "query, and report it if it was called.",
            hint="Call init_beanie() before the first query, and report it if it was called.",
        )
    return value
