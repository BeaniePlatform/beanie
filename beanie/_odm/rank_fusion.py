"""
Hybrid search through the `$rankFusion` aggregation stage (MongoDB 8.1+):
several ranked sub-pipelines, each a `vector_search()` or `search()` query,
merged into one list by reciprocal rank fusion. Built by
`Document.rank_fusion(...)`.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from beanie._odm.queries.source import TextSearch, VectorSearch
from beanie.exceptions import SearchDefinitionError

if TYPE_CHECKING:
    from beanie._odm.queries.find.many import FindMany


@dataclass(frozen=True)
class LegRefusal:
    """An option of a search query that a leg of `rank_fusion()` cannot use:
    the name, how to tell that the leg has it, what is true about a fusion
    that makes it useless, and the advice that fits that option."""

    option: str
    used: Callable[["FindMany[Any]"], bool]
    why: str
    hint: str


# The one list of what a leg refuses; each entry has its own advice.
LEG_REFUSALS = (
    LegRefusal(
        "sort",
        lambda leg: bool(leg.spec.cut.sort),
        "a fused result is ordered by the fusion score, not by a sort of a leg",
        "Remove sort() from that search; the rows come back by the fused "
        "score.",
    ),
    LegRefusal(
        "skip",
        lambda leg: leg.spec.cut.skip != 0,
        "a leg cannot skip rows: the fusion ranks whole lists",
        "Remove skip() from that search; skip rows of the fused result with "
        "rank_fusion(...).skip(n).",
    ),
    LegRefusal(
        "limit",
        lambda leg: leg.spec.cut.limit != 0,
        "the size of the fused result is the limit of rank_fusion()",
        "Remove limit() from that search and give limit= to rank_fusion() "
        "for the size of the result.",
    ),
    LegRefusal(
        "fetch_links",
        lambda leg: bool(leg.spec.fetch_links),
        "a rank fusion does not load links",
        "Remove fetch_links from that search.",
    ),
)


class RankFusion:
    """The legs and weights of one `$rankFusion` stage."""

    call: ClassVar[str] = "rank_fusion()"

    def __init__(
        self,
        legs: Mapping[str, "FindMany[Any]"],
        weights: Mapping[str, float] | None = None,
    ) -> None:
        if len(legs) < 2:
            raise SearchDefinitionError(
                "rank_fusion() needs at least two searches to merge, "
                f"got {len(legs)}",
                hint="Give two or more searches, each a search() or vector_search() query.",
            )
        for name, leg in legs.items():
            self._check_leg(name, leg)
        unknown = set(weights or {}) - set(legs)
        if unknown:
            raise SearchDefinitionError(
                f"weights names {sorted(unknown)}, which are not among the "
                f"searches {sorted(legs)}",
                hint="Name only searches that are in the call.",
            )
        self.legs = dict(legs)
        self.weights = dict(weights) if weights else None

    @staticmethod
    def _check_leg(name: str, leg: "FindMany[Any]") -> None:
        if not name.isidentifier():
            raise SearchDefinitionError(
                f"rank_fusion(): the name '{name}' of a search must be a "
                "plain identifier",
                hint="Use a name such as 'text' or 'vector': letters, digits and underscore, not starting with a digit.",
            )
        if not isinstance(leg.spec.source, TextSearch | VectorSearch):
            raise SearchDefinitionError(
                f"rank_fusion(): '{name}' must be a vector_search() or "
                "search() query",
                hint="Build each search with search(...) or vector_search(...) first.",
            )
        for refusal in LEG_REFUSALS:
            if refusal.used(leg):
                raise SearchDefinitionError(
                    f"rank_fusion(): '{name}' cannot use {refusal.option}: "
                    f"{refusal.why}",
                    hint=refusal.hint,
                )

    async def resolved(self) -> "RankFusion":
        """A fusion whose legs have their text embedded: the legs are new
        queries (a query never changes), and this fusion stays. It gives
        itself back when no leg has a text to embed."""
        legs = {
            name: await leg.resolve_query_text()
            for name, leg in self.legs.items()
        }
        if all(legs[name] is leg for name, leg in self.legs.items()):
            return self
        return RankFusion(legs, self.weights)

    def showing_deleted(self) -> "RankFusion":
        """A fusion whose searches show the rows marked as deleted: they are
        queries of their own (a query never changes), so each one is made
        again with the new scope."""
        legs = {
            name: leg._showing_deleted() for name, leg in self.legs.items()
        }
        return RankFusion(legs, self.weights)

    def stage(self, score_details: bool) -> dict[str, Any]:
        body: dict[str, Any] = {
            "input": {
                "pipelines": {
                    name: leg.build_aggregation_pipeline()
                    for name, leg in self.legs.items()
                }
            }
        }
        if self.weights:
            body["combination"] = {"weights": dict(self.weights)}
        if score_details:
            body["scoreDetails"] = True
        return {"$rankFusion": body}

    def cache_key_parts(self) -> list[Any]:
        return [
            self.weights,
            {
                name: [
                    leg.get_filter_query(),
                    leg._search_cache_key_parts(),
                ]
                for name, leg in self.legs.items()
            },
        ]
