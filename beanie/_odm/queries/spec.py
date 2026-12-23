"""The frozen description of a query.

A query keeps one `QuerySpec` and no copies of its fields. A step of the
chain does not edit the spec: it replaces it with a new one, so a spec that
was handed out (for a cache key, for a write, for another query) never changes
under the reader.
"""

import dataclasses
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Self

from pydantic import BaseModel
from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm.enums import OnError
from beanie._odm.operators.compile import refuse_in_command
from beanie._odm.queries.cut import Cut
from beanie._odm.queries.scope import Scope
from beanie._odm.queries.sort_keys import Keys, combine
from beanie._odm.utils.query_checks import refuse_bool_criterion
from beanie.exceptions import QueryError, UsageError

if TYPE_CHECKING:
    from beanie._odm.queries.source import Source


def check_criteria(criteria: Iterable[Any]) -> None:
    """Refuse a criterion that is None or a bool, where the query is built:
    None comes from `cond if flag else None` and a bool comes from comparing
    plain values or using `is`/`in`/`not` on a field.

    :raises QueryError: a criterion is None, a bool, or an operator of an update
    """
    for number, criterion in enumerate(criteria, 1):
        if criterion is None:
            raise QueryError(
                "a search criterion is None",
                hint="A condition that is None is a bug of the caller, for "
                "example `cond if flag else None`. Leave the criterion out, "
                "or give it a real condition; to match every document call "
                "find() with no criteria.",
            )
        refuse_bool_criterion(number, criterion)
        refuse_in_command(criterion, "find")


# the driver arguments that the update and the delete of the driver take
WRITE_OPTIONS = ("collation", "hint")


@dataclass(frozen=True, slots=True)
class QuerySpec:
    """What a query asks for.

    :param cut: the sort keys as (field, direction) pairs, in order, the
        rows passed over first and the cap on the rows, as one value (a skip
        or limit of 0 is not set)
    :param session: the client session the query runs in
    :param database: the database the query runs in
    :param pymongo_kwargs: the extra arguments for the driver call; a read
        only mapping (the spec keeps its own copy of the dict it is given)
    :param ignore_cache: read from the database even if a result is cached
    :param projection_model: the model the results are shaped into
    :param filter: the criteria of the user, all of which must hold
    :param fetch_links: also fetch the documents that links point to
    :param nesting_depth: how deep links are followed; None keeps the
        setting of the model
    :param nesting_depths_per_field: how deep links are followed, per field
        (read only)
    :param scope: the rules of the model: the class that is visible, the
        children, the rows marked deleted (`scope_filter` turns them into
        criteria; they are not in `filter`)
    :param source: the one source of the rows of a search query: the
        `$search` of `search()`, the `$vectorSearch` of `vector_search()`
        (with the text that is embedded when the query runs) or the
        `rank_fusion()`
    """

    cut: Cut = field(default_factory=Cut)
    session: AsyncClientSession | None = None
    database: AsyncDatabase | None = None
    pymongo_kwargs: Mapping[str, Any] = field(default_factory=dict)
    ignore_cache: bool = False
    projection_model: type[BaseModel] | None = None
    filter: tuple[Mapping[str, Any], ...] = ()
    fetch_links: bool = False
    nesting_depth: int | None = None
    nesting_depths_per_field: Mapping[str, int] | None = None
    scope: Scope = field(default_factory=Scope)
    source: "Source | None" = None
    raw: bool = False
    raw_projection: Mapping[str, Any] | None = None
    on_error: OnError = OnError.STRICT

    def __hash__(self) -> int:
        # a UsageError is also a TypeError: hash() and a dict key still get
        # the error the hash protocol asks for
        raise UsageError(
            "a QuerySpec is not hashable: it holds the driver arguments, "
            "which are dicts and may hold lists",
            hint="Use the query itself or its filter as the key, not its spec.",
        )

    def __post_init__(self) -> None:
        # a frozen spec holds a read only copy, so that nobody changes the
        # arguments in place and two queries never share a change
        object.__setattr__(
            self, "pymongo_kwargs", MappingProxyType(dict(self.pymongo_kwargs))
        )
        for attr in ("nesting_depths_per_field", "raw_projection"):
            mapping = getattr(self, attr)
            if mapping is not None:
                object.__setattr__(self, attr, MappingProxyType(dict(mapping)))

    def __reduce__(self) -> tuple[Any, tuple[dict[str, Any]]]:
        # a read only mapping cannot be pickled: it goes as a dict
        fields = {
            item.name: getattr(self, item.name)
            for item in dataclasses.fields(self)
        }
        fields["pymongo_kwargs"] = dict(self.pymongo_kwargs)
        if self.nesting_depths_per_field is not None:
            fields["nesting_depths_per_field"] = dict(
                self.nesting_depths_per_field
            )
        if self.raw_projection is not None:
            fields["raw_projection"] = dict(self.raw_projection)
        return (_rebuild, (fields,))

    def __copy__(self) -> Self:
        # a spec never changes, so a copy of it is the spec itself (a session
        # and a database cannot be copied at all)
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        return self

    def replace(self, **changes: Any) -> Self:
        """A new spec with the given fields changed; this one stays.

        :raises TypeError: a name is not a field of the spec
        """
        return dataclasses.replace(self, **changes)

    def with_filter(self, conditions: Iterable[Mapping[str, Any]]) -> Self:
        """A new spec with the conditions added after the ones it has.

        :raises QueryError: a criterion is None (see `check_criteria`)
        """
        added = tuple(conditions)
        check_criteria(added)
        return self.replace(filter=(*self.filter, *added))

    def with_pymongo(self, arguments: Mapping[str, Any]) -> Self:
        """A new spec with the driver arguments added; a name that is in the
        spec already takes the new value."""
        return self.replace(
            pymongo_kwargs={**self.pymongo_kwargs, **arguments}
        )

    def write_options(self) -> dict[str, Any]:
        """The driver arguments of the query that an update or a delete takes
        as they are: the collation decides which documents the filter matches,
        the hint chooses the index of the filter. The other arguments are for
        a read."""
        return {
            name: value
            for name, value in self.pymongo_kwargs.items()
            if name in WRITE_OPTIONS
        }

    def sorted_by(self, keys: Keys, merge: bool) -> Self:
        """A new spec with the keys added to the sort. The rule for a field
        that is already in the sort is that of `combine`.

        :raises QueryError: a field is in the sort already and `merge` is False
        """
        return self.replace(
            cut=self.cut.with_sort(combine(list(self.cut.sort), keys, merge))
        )


def _rebuild(fields: dict[str, Any]) -> QuerySpec:
    return QuerySpec(**fields)
