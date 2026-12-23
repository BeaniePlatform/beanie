"""Result containers for find queries that collect row validation errors."""

from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from pydantic import ValidationError

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class RowError:
    """One stored row that failed model validation during a COLLECT read."""

    id: Any
    error: ValidationError
    hint: str


@dataclass(frozen=True, slots=True)
class ReadResult(Generic[T]):
    """Outcome of a find query executed with `on_error=OnError.COLLECT`."""

    documents: list[T]
    errors: list[RowError]
