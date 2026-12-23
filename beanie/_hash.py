"""Process-independent deterministic hashing for structured Python values.

A `set` or `frozenset` iterates in an order that depends on `PYTHONHASHSEED`,
so `repr(...)` changes across processes. `_canonical` turns unordered
containers into sorted tuples and tags models and dataclasses with their type
name so distinct types with the same fields never collide.
"""

from __future__ import annotations

import hashlib
from dataclasses import fields, is_dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel


def _canonical(value: Any) -> Any:
    if isinstance(value, (set, frozenset)):
        return tuple(sorted((_canonical(item) for item in value), key=repr))
    if isinstance(value, (tuple, list)):
        return tuple(_canonical(item) for item in value)
    if isinstance(value, StrEnum):
        return (type(value).__name__, str(value.value))
    if isinstance(value, BaseModel):
        return (type(value).__name__, _canonical(dict(value)))
    if is_dataclass(value) and not isinstance(value, type):
        return (
            type(value).__name__,
            _canonical(
                {f.name: getattr(value, f.name) for f in fields(value)}
            ),
        )
    if isinstance(value, dict):
        return tuple(
            (key, _canonical(item)) for key, item in sorted(value.items())
        )
    return value


def stable_hash(*parts: object) -> str:
    """SHA-256 hex digest of `parts`, independent of `PYTHONHASHSEED`."""
    return hashlib.sha256(repr(_canonical(parts)).encode()).hexdigest()
