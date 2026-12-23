"""The one list of the options of a find.

Every entry that starts or changes a find (`Document.find`, `find_one`,
`find_many`, `find_all`, `get`, `count`, and the same steps of a query chain)
takes the options of this list and nothing else. A new option is added here
and in `apply_options`, and every entry has it.

The rule of a chain step: an option that is not given keeps what the earlier
step set, an option that is given replaces it (the last one wins).
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, TypedDict

from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.enums import OnError
from beanie._odm.queries.scope import Deleted
from beanie._odm.queries.sort_keys import SortKey
from beanie._odm.queries.spec import QuerySpec
from beanie._odm.utils.query_checks import (
    check_on_error,
    check_raw_and_on_error,
)
from beanie.exceptions import QueryError


class DriverOptions(TypedDict, total=False):
    """The driver arguments that a read takes. Other names still reach the
    driver as they are, but are not part of the typed list."""

    collation: Any
    hint: Any
    max_time_ms: int | None
    batch_size: int
    allow_disk_use: bool
    no_cursor_timeout: bool
    comment: Any
    let: Mapping[str, Any] | None


class ScopeOptions(TypedDict, total=False):
    """The options that every call of a model has: the client session and
    the scope (the child classes, the rows marked deleted). The search entries
    (`search`, `vector_search`, `find_similar`, `rank_fusion`) take only
    these, besides their own arguments."""

    session: AsyncClientSession | None
    with_children: bool
    with_deleted: bool


class ScopedDistinctOptions(ScopeOptions, DriverOptions, total=False):
    """The options of `Model.distinct`: those of `ScopeOptions` and the
    driver arguments."""


class ScopedAggregateOptions(ScopedDistinctOptions, total=False):
    """The options of `Model.aggregate`, `sum`, `avg`, `min` and `max`: those
    of `ScopedDistinctOptions` and `ignore_cache`."""

    ignore_cache: bool


class ReadOptions(ScopedAggregateOptions, total=False):
    """The options of a find that are not about the cut of the result.
    `find_all` takes `skip`, `limit` and `sort` as arguments of its own and
    these as options.

    Names that are not in the list go to the driver as they are (for
    example `collation`, `max_time_ms`, `batch_size`, `allow_disk_use`,
    `no_cursor_timeout`, `comment`, `let`, `hint`).
    """

    fetch_links: bool
    nesting_depth: int | None
    nesting_depths_per_field: dict[str, int] | None


class FindOneOptions(ReadOptions, total=False):
    """The options of a find of one document: those of `ReadOptions`, and
    `skip` and `sort`, which pick the document. It has no `limit`: the call
    reads one row."""

    skip: int | None
    sort: SortKey | None


class FindOptions(FindOneOptions, total=False):
    """The options of a find of many: those of `FindOneOptions`, the cap
    on the rows, and `on_error`."""

    limit: int | None
    on_error: OnError


# The typed names that go to the driver as they are.
DRIVER_NAMES = frozenset(DriverOptions.__annotations__)
# The names that Beanie itself reads.
OWN_NAMES = (
    frozenset({*FindOptions.__annotations__, *ReadOptions.__annotations__})
    - DRIVER_NAMES
)

# The options that a query step applies to a method of its own, because
# they have a check or a merge rule there.
QUERY_LEVEL = frozenset({"skip", "limit", "sort", "session"})


def apply_options(spec: QuerySpec, options: Mapping[str, Any]) -> QuerySpec:
    """The spec with the options of a step applied.

    The options of `QUERY_LEVEL` are not read here. A name that is not in
    `FindOptions` is a driver argument, except `lazy_parse`, which Beanie 3
    removed: every find call and every step of a chain takes its options
    through this function, so this is the one place that refuses it.

    :raises QueryError: `lazy_parse` is given
    """
    if "lazy_parse" in options:
        # without this it would travel on to pymongo as a find option
        # and only fail when the query runs
        raise QueryError(
            "lazy_parse was removed in Beanie 3. To read only some "
            "fields of large documents, use projection_model (see the "
            "reading large documents page in the docs).",
            hint="Pass the model that holds the fields to read: find(..., projection_model=Summary).",
        )
    changes: dict[str, Any] = {}
    for name in (
        "ignore_cache",
        "fetch_links",
        "nesting_depth",
        "nesting_depths_per_field",
    ):
        if options.get(name) is not None:
            changes[name] = options[name]
    if "on_error" in options and options["on_error"] is not None:
        check_on_error(options["on_error"])
        changes["on_error"] = options["on_error"]
    check_raw_and_on_error(spec.raw, changes.get("on_error", spec.on_error))
    scope = spec.scope
    if options.get("with_children") is not None:
        scope = replace(scope, with_children=bool(options["with_children"]))
    if options.get("with_deleted") is not None:
        deleted: Deleted = "all" if options["with_deleted"] else "hidden"
        scope = replace(scope, deleted=deleted)
    if scope != spec.scope:
        changes["scope"] = scope
    driver = {
        name: value
        for name, value in options.items()
        if name in DRIVER_NAMES or name not in OWN_NAMES
    }
    spec = spec.replace(**changes) if changes else spec
    return spec.with_pymongo(driver) if driver else spec


SCOPE_OPTIONS = ("with_children", "with_deleted")


def take_scope(
    spec: QuerySpec, options: Mapping[str, Any]
) -> tuple[QuerySpec, dict[str, Any]]:
    """The spec with the scope options of a call applied (a step of a chain
    that reads with `distinct` or `aggregate`), and the other arguments, which
    are the driver arguments of the call."""
    scope = {name: options[name] for name in SCOPE_OPTIONS if name in options}
    rest = {k: v for k, v in options.items() if k not in SCOPE_OPTIONS}
    return apply_options(spec, scope), rest


def split_scope(
    options: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The scope options of a call and the other options. A call of a model
    (`Model.sum`, `Model.aggregate`, `Model.distinct`) reads the scope when it
    makes the `find_all` query and hands the others on."""
    scope = {name: options[name] for name in SCOPE_OPTIONS if name in options}
    rest = {k: v for k, v in options.items() if k not in SCOPE_OPTIONS}
    return scope, rest
