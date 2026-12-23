"""Which top level names a model declares: the one rule for a write by object
and for the panel."""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel


def undeclared_names(
    model: type[BaseModel], names: Iterable[str]
) -> list[str]:
    """
    The names the model does not declare, sorted, as they are stored (a field
    is known by its name and by its alias, and `_id` always). None when the
    model keeps extra fields. A model drops an undeclared key without a word,
    so the places that write say it instead.
    """
    if model.model_config.get("extra") == "allow":
        return []
    known = {"_id"}
    for name, field in model.model_fields.items():
        known.add(name)
        known.add(field.alias or name)
    return sorted({key for key in names if key not in known})
