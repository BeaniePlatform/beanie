"""
The warning at role grant. Sensitive[T] protects
the object, not the query: a role granted on a collection with such fields
sees them as they are. The one text below says so and names the way out.
It is shown when a role is made or changed, in the panel form and in the
command line, never at a request.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from beanie._odm.fields.sensitive import sensitive_fields
from beanie._rights import Right
from beanie._sensitive import _collection_of
from beanie.platform.access._role import AccessRole, effective

__all__ = ["WARNING_TEXT", "role_grant_warnings"]

# the rights that let a role see the values of a field: a query reads them too
_READS = (Right.READ, Right.QUERY, Right.EXPORT, Right.HISTORY)

WARNING_TEXT = (
    'Collection "{collection}" has fields marked Sensitive ({fields}). '
    "A role granted on it sees them as they are. To keep them out of its sight, "
    "grant the role a view without these fields."
)


def role_grant_warnings(models: Iterable[Any], role: AccessRole) -> list[str]:
    """One text for each collection of `models` with Sensitive fields that
    the role lets it read, query, export or see the history of. Sorted by
    collection. A collection with sensitive fields is never non sensitive,
    so the role reaches it only by `all` or by naming it."""
    fields: dict[str, set[str]] = {}
    for model in models:
        found = sensitive_fields(model)
        if found:
            fields.setdefault(_collection_of(model), set()).update(found)
    merged = effective([role])
    return [
        WARNING_TEXT.format(
            collection=collection, fields=", ".join(sorted(paths))
        )
        for collection, paths in sorted(fields.items())
        if any(merged.holds(right, collection) for right in _READS)
    ]
