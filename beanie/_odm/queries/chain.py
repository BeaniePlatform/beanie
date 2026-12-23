"""One way to make the next query of a chain.

A query never changes after it is made. A step of the chain makes a new query
that holds the changed values; the query it was called on stays as it was, so
a query can be kept in a module constant and shared between tasks and threads.
"""

from typing import Any, Self

from beanie._odm.queries.options import SpecFieldsInterface
from beanie._odm.queries.spec import QuerySpec


class Evolving:
    """The one place where a query is made from another query.

    A query holds its spec and a few values that are never changed in place
    (the model, the encoders, the filter of a write, the update expressions as
    a tuple). The next query holds the same values, with the ones that the
    step changed replaced. Nothing is deep copied: the spec is frozen, and
    what the spec holds (a session, a database) cannot be copied.
    """

    def _evolve(self, **changes: Any) -> Self:
        """A new query with the given attributes replaced; this one stays."""
        made = object.__new__(type(self))
        for name, value in {**vars(self), **changes}.items():
            setattr(made, name, value)
        return made


class ImmutableQuery(Evolving, SpecFieldsInterface):
    """A query that holds a frozen spec: a step replaces the spec."""

    def __copy__(self) -> Self:
        # a query never changes, so a copy of it is the query itself (its
        # database and session cannot be copied at all)
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        return self

    def _with_spec(self, spec: QuerySpec) -> Self:
        """A new query that holds `spec`; this one stays."""
        return self._evolve(spec=spec)
