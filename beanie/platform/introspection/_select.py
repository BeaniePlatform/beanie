"""The one rule that picks collections by name: `Name` and `Prefix`."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence

from beanie._rights_patterns import Matcher, matches_any
from beanie.exceptions import IntrospectionError
from beanie.platform.introspection._ir import CollectionSchema, DatabaseSchema


def check_patterns(argument: str, patterns: Iterable[Matcher] | None) -> None:
    """Refuse a text where a list of matchers is expected, and a list of
    texts: a collection is named by a `Name` or a `Prefix`."""
    if patterns is None:
        return
    if isinstance(patterns, str | bytes):
        raise IntrospectionError(
            f"{argument} must be a list of Name or Prefix, not one text: "
            f"{patterns!r}",
            hint=f'Write {argument}=[Name("{patterns}")] (a list) to name '
            "one collection.",
        )
    for item in patterns:
        if isinstance(item, str | bytes):
            raise IntrospectionError(
                f"{argument} holds the text {item!r}, a collection is named "
                "by a Name or a Prefix",
                hint=f'Write Name("{item}") for one collection, or '
                f'Prefix("{item}") for every name that starts so.',
            )


def matches(
    name: str,
    only: Sequence[Matcher] | None,
    exclude: Iterable[Matcher],
) -> bool:
    """Whether a collection name passes `only` and `exclude`."""
    if only is not None and not matches_any(tuple(only), name):
        return False
    return not matches_any(tuple(exclude), name)


def select_collections(
    schema: DatabaseSchema,
    only: Sequence[Matcher] | None,
    exclude: Collection[Matcher],
) -> list[CollectionSchema]:
    """The real collections of `schema` that pass `only` and `exclude`."""
    check_patterns("only", only)
    check_patterns("exclude", exclude)
    return [
        collection
        for collection in schema.collections
        if collection.kind != "view"
        and collection.error is None
        and matches(collection.name, only, exclude)
    ]


def select_collection_names(
    names: Iterable[str],
    only: Sequence[Matcher] | None,
    exclude: Collection[Matcher],
) -> list[str]:
    """Sorted non-system collection names that pass `only` and `exclude`."""
    check_patterns("only", only)
    check_patterns("exclude", exclude)
    return [
        name
        for name in sorted(names)
        if not name.startswith("system.") and matches(name, only, exclude)
    ]
