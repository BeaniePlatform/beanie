"""Sort, skip and limit of a query as ONE value."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from beanie._odm.queries.sort_keys import refuse_repeated


@dataclass(frozen=True)
class Cut:
    """The sort, the skip and the limit of a query. A skip or limit of 0 is
    not set. The skip and the limit are checked once, at `skip()` and
    `limit()` (the call of the user); a field that the sort names twice is
    found when the stages are built."""

    sort: Sequence[tuple[str, Any]] = ()
    skip: int = 0
    limit: int = 0

    def with_sort(self, sort: Sequence[tuple[str, Any]]) -> "Cut":
        return replace(self, sort=tuple(sort))

    def with_skip(self, skip: int) -> "Cut":
        return replace(self, skip=skip)

    def with_limit(self, limit: int) -> "Cut":
        return replace(self, limit=limit)

    def unordered(self) -> "Cut":
        """No sort, no skip, no limit: the whole result."""
        return Cut()

    @property
    def is_set(self) -> bool:
        return bool(self.sort or self.skip or self.limit)

    def stages(self) -> list[dict[str, Any]]:
        """The `$sort`, `$skip` and `$limit` stages, always in this order. A
        field that the sort names twice is an error that names the field and
        both directions."""
        stages: list[dict[str, Any]] = []
        if self.sort:
            refuse_repeated(self.sort)
            stages.append({"$sort": {f: int(d) for f, d in self.sort}})
        if self.skip > 0:
            stages.append({"$skip": self.skip})
        if self.limit > 0:
            stages.append({"$limit": self.limit})
        return stages

    def cache_key_parts(self) -> dict[str, Any]:
        return {
            "sort": list(self.sort),
            "skip": self.skip,
            "limit": self.limit,
        }
