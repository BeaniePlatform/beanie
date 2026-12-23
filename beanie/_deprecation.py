"""
The one place that makes the warning for a deprecated thing. Every deprecated
method, function, parameter, setting name and old import path calls
`warn_deprecated` itself, with an explicit call at the place (no decorator,
no global switch), so the text is the same everywhere:

    <old> is deprecated, use <new>. It will be removed in a future release.

The warning is a plain `DeprecationWarning`.
"""

import warnings
from dataclasses import dataclass
from typing import Any

from beanie._renames import load
from beanie.exceptions import UsageError


def deprecation_text(old: str, new: str) -> str:
    """The text of the warning for `old`, which `new` replaces."""
    return (
        f"{old} is deprecated, use {new}. "
        "It will be removed in a future release."
    )


@dataclass(frozen=True, slots=True)
class Member:
    """A row of the table of deprecated members (methods, properties) of the
    classes of Beanie: the old name, what replaces it, the release that first
    warns and the day the warning was made, which counts the minimum life of
    the name (three releases and three months, whichever is longer)."""

    old: str
    new: str
    since: str
    date: str

    def text(self) -> str:
        return deprecation_text(self.old, self.new)


def _rows(*rows: tuple[str, str]) -> dict[str, Member]:
    return {old: Member(old, new, "3.0", "2026-12-04") for old, new in rows}


# The one table of deprecated members. A call `warn_member("<old>")` stands at
# the place of each old name, and tests/names_1880 checks that every call has
# a row and every row has a call.
MEMBERS: dict[str, Member] = _rows(
    ("Model.get_settings()", "Model.beanie_model.settings"),
    ("Model.get_collection_name()", "Model.beanie_model.collection_name"),
    ("Model.get_bson_encoders()", "Model.beanie_model.bson_encoders"),
    ("Model.get_model_type()", "Model.beanie_model.model_type"),
    ("Model.get_link_fields()", "Model.beanie_links.fields"),
    (
        "Model.use_state_management()",
        "Model.beanie_model.use_state_management",
    ),
    (
        "Model.inspect_collection()",
        "Model.beanie_model.inspect_collection()",
    ),
    ("Document.is_changed", "Document.beanie_state.is_changed"),
    ("Document.has_changed", "Document.beanie_state.has_changed"),
    ("Document.get_changes()", "Document.beanie_state.changes()"),
    (
        "Document.get_previous_changes()",
        "Document.beanie_state.previous_changes()",
    ),
    ("Document.rollback()", "Document.beanie_state.rollback()"),
    ("Document.sync()", "Document.refresh()"),
    ("Document.get_saved_state()", "Document.beanie_state.saved_state"),
    (
        "Document.get_previous_saved_state()",
        "Document.beanie_state.previous_saved_state",
    ),
    ("pymongo_db", "Model.beanie_model.pymongo_database()"),
    ("pymongo_collection", "Model.beanie_model.pymongo_collection()"),
    ("MergeStrategy.local", "MergeStrategy.LOCAL"),
    ("MergeStrategy.remote", "MergeStrategy.REMOTE"),
    ("Granularity.seconds", "Granularity.SECONDS"),
    ("Granularity.minutes", "Granularity.MINUTES"),
    ("Granularity.hours", "Granularity.HOURS"),
    ("GeoWithinTypes.Polygon", "GeoWithinTypes.POLYGON"),
    ("GeoWithinTypes.MultiPolygon", "GeoWithinTypes.MULTI_POLYGON"),
)


def warn_member(key: str, *, stacklevel: int = 2) -> None:
    """Warn that the member in row `key` of `MEMBERS` is deprecated. The
    explicit call stands in the old member itself; `stacklevel` counts as in
    `warn_deprecated`."""
    row = MEMBERS[key]
    warnings.warn(row.text(), DeprecationWarning, stacklevel=stacklevel + 1)


class OldMember:
    """The old lower case name of an enum member. It stands in
    the body of the enum, where a descriptor is not a member: reading it warns
    with the text of row `key` of `MEMBERS` and gives the new member. The
    stored values do not change."""

    def __init__(self, key: str, member: str) -> None:
        self.key = key
        self.member = member

    def __get__(self, instance: object, owner: Any = None) -> Any:
        if owner is None:
            owner = type(instance)
        warn_member(self.key, stacklevel=2)
        return owner[self.member]


def warn_deprecated(old: str, new: str, *, stacklevel: int = 2) -> None:
    """
    Warn that `old` is deprecated. `stacklevel` counts as in
    `warnings.warn`, from the function that calls this one: 2 (the default)
    points at the line that called that function.
    """
    warnings.warn(
        deprecation_text(old, new),
        DeprecationWarning,
        stacklevel=stacklevel + 1,
    )


def warn_old_module(module: str, *, stacklevel: int = 2) -> None:
    """
    Warn that an old module path is deprecated. It is called by the body of
    the old module, so the default points at the line that imports it. The
    new places are read from the table of renames (`_renames.json`).
    """
    entries = [e for e in load() if e.old_module == module and e.new_module]
    if not entries:
        raise UsageError(
            f"{module} is not in the table of renames (_renames.json), so "
            "the warning has no new place to name",
            hint="Add the old module and its new place to _renames.json.",
        )
    new = " and ".join(sorted({e.new_module or "" for e in entries}))
    warn_deprecated(module, new, stacklevel=stacklevel + 1)
