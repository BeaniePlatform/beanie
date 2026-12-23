"""The source of the rows of a search query.

A query has at most one source: `search()` (`$search`), `vector_search()`
(`$vectorSearch`) or `rank_fusion()` (`$rankFusion`). The spec holds it as ONE
field, `QuerySpec.source`, and `refuse_second_source` is the one place that
says a second one cannot come."""

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, TypeAlias

from beanie.exceptions import QueryError

if TYPE_CHECKING:
    from beanie._odm.fields.vector import VectorIndex
    from beanie._odm.rank_fusion import RankFusion


@dataclass(frozen=True)
class TextSearch:
    """The `$search` stage of `search()`."""

    stage: Mapping[str, Any]
    call: ClassVar[str] = "search()"

    def first_stage(self) -> dict[str, Any]:
        return dict(copy.deepcopy(self.stage))

    def cache_key_parts(self) -> list[Any]:
        return [self.stage, None]


@dataclass(frozen=True)
class VectorSearch:
    """The `$vectorSearch` stage of `vector_search()`; `text` is the text
    that is embedded when the query runs, with the index that embeds it.
    `criteria` are the conditions of the user that were folded into the
    `filter` of the stage, kept so that the filter can be built again with
    another scope (`rank_fusion(with_deleted=True)`)."""

    stage: Mapping[str, Any]
    text: "tuple[str, VectorIndex] | None" = None
    criteria: tuple[Mapping[str, Any] | bool, ...] = ()
    call: ClassVar[str] = "vector_search()"

    @property
    def waits_for_its_vector(self) -> bool:
        """A vector search by text that is not embedded yet: its stage has no
        `queryVector`."""
        return (
            self.text is not None
            and "queryVector" not in (self.stage["$vectorSearch"])
        )

    def first_stage(self) -> dict[str, Any]:
        return dict(copy.deepcopy(self.stage))

    def cache_key_parts(self) -> list[Any]:
        # a query text is keyed by the text, never by the vector it later
        # turns into, so the key is the same before and after embedding
        if self.text is None:
            return [None, self.stage]
        body = {
            key: value
            for key, value in self.stage["$vectorSearch"].items()
            if key != "queryVector"
        }
        return [None, {"$vectorSearch": body, "text": self.text[0]}]


Source: TypeAlias = "TextSearch | VectorSearch | RankFusion"


def refuse_second_source(current: "Source | None", wanted: str) -> None:
    """A query has one source: refuse the call `wanted` (`search()`,
    `vector_search()` or `rank_fusion()`) when `current` is set."""
    if current is None:
        return
    from beanie._odm.rank_fusion import RankFusion

    if current.call == wanted:
        if wanted == VectorSearch.call:
            raise QueryError(
                "vector_search() was already called on this query: a second "
                "call would build a new $vectorSearch stage without the "
                "filter that the first one took in.",
                hint="Call vector_search() once, on the query that holds the "
                "filter: Model.find(...).vector_search(...).",
            )
        raise QueryError(
            f"{wanted} was already called on this query: a second call "
            "would replace the first source without a word.",
            hint=f"Call {wanted} once; to combine searches use "
            "Model.rank_fusion(...).",
        )
    if wanted == RankFusion.call:
        raise QueryError(
            "rank_fusion() cannot be combined with search() "
            "or vector_search(): each must be the first stage "
            "of the pipeline.",
            hint="Call rank_fusion on its own: the searches go into rank_fusion, not before it.",
        )
    others = (
        "vector_search() or rank_fusion()"
        if wanted == TextSearch.call
        else "search() or rank_fusion()"
    )
    raise QueryError(
        f"{wanted} cannot be combined with {others}: each must be the first "
        "stage of the pipeline.",
        hint="Use one of them per query; to combine searches use rank_fusion alone.",
    )
