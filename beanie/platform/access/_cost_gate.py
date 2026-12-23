"""What a request costs the database, and the refusals of that.

The deep-page limit, the plan of a pipeline (`explain`) and the plan of the
filter of a write, which a policy may refuse when it reads a whole big
collection. The functions take the database and the policy and hold no state;
`DataService` (in `_service`) stays the one door and calls them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import pymongo
from pymongo.errors import OperationFailure

from beanie._odm.queries.capabilities import allows
from beanie._odm.queries.commands import ExplainVerbosity
from beanie._pipeline import pipeline_sources
from beanie.database import Database
from beanie.exceptions import PolicyError
from beanie.platform.access._policy import Policy
from beanie.platform.access._scoped import scoped_find
from beanie.platform.explore._cost import (
    Cost,
    assess,
    parse_explain,
    refuse_full_scan,
)

if TYPE_CHECKING:
    from beanie._odm.queries.find.many import FindMany
    from beanie.documents import Document

UNAUTHORIZED = 13


async def index_names(model: type[Document]) -> tuple[str, ...]:
    """
    The names of the indexes of the collection of a model, or none when the
    model is a read-only view (views have no indexes) or the database user
    may not list them: a role that can read and write but has no
    `listIndexes` still gets its request answered, only the advice about
    indexes is missing.
    """
    if not allows(model, "write"):
        return ()
    try:
        return tuple(await model.index_names())
    except OperationFailure as error:
        if error.code == UNAUTHORIZED:
            return ()
        raise


def check_skip(policy: Policy, skip: int) -> None:
    """Refuse a page deeper than the policy allows."""
    if skip > policy.max_skip:
        raise PolicyError(
            f"skip {skip} is above the maximum of {policy.max_skip}",
            hint="Filter or sort on a field instead of paging deep.",
        )


def _lookup_subpipelines(
    stages: Sequence[Mapping[str, Any]],
    *,
    in_facet: bool = False,
) -> list[tuple[str, Sequence[Mapping[str, Any]]]]:
    found: list[tuple[str, Sequence[Mapping[str, Any]]]] = []
    for stage in stages:
        lookup = stage.get("$lookup")
        if isinstance(lookup, Mapping) and isinstance(
            target := lookup.get("from"), str
        ):
            sub = lookup.get("pipeline")
            if isinstance(sub, list | tuple):
                sub_stages = [s for s in sub if isinstance(s, Mapping)]
                found.append((target, sub_stages))
                found.extend(
                    _lookup_subpipelines(sub_stages, in_facet=in_facet)
                )
            elif in_facet:
                foreign_field = lookup.get("foreignField")
                probe: Sequence[Mapping[str, Any]] = (
                    [{"$match": {foreign_field: None}}]
                    if isinstance(foreign_field, str) and foreign_field
                    else []
                )
                found.append((target, probe))
        graph = stage.get("$graphLookup")
        if isinstance(graph, Mapping) and isinstance(
            target := graph.get("from"), str
        ):
            # every step of the search reads the joined collection on
            # `connectToField`, so its plan is the plan of a match on it
            to_field = graph.get("connectToField")
            found.append(
                (
                    target,
                    [{"$match": {to_field: None}}]
                    if isinstance(to_field, str) and to_field
                    else [],
                )
            )
        union = stage.get("$unionWith")
        if isinstance(union, Mapping):
            sub = union.get("pipeline")
            if isinstance(sub, list | tuple):
                sub_stages = [s for s in sub if isinstance(s, Mapping)]
                found.extend(
                    _lookup_subpipelines(sub_stages, in_facet=in_facet)
                )
        facet = stage.get("$facet")
        if isinstance(facet, Mapping):
            for branch in facet.values():
                branch_stages = [
                    s
                    for s in (
                        branch if isinstance(branch, list | tuple) else ()
                    )
                    if isinstance(s, Mapping)
                ]
                found.extend(
                    _lookup_subpipelines(branch_stages, in_facet=True)
                )
    return found


async def _size_and_indexes(
    database: Database, model: type[Document]
) -> tuple[int, tuple[str, ...]]:
    """The estimated number of documents of the collection of a model and the
    names of its indexes, in `database`."""
    with database:
        return await model.estimated_count(), await index_names(model)


async def explain_pipeline(
    database: Database,
    policy: Policy,
    models: Mapping[str, type[Document]],
    collection: str,
    stages: Sequence[Mapping[str, Any]],
    *,
    with_deleted: bool,
    verbosity: ExplainVerbosity = "queryPlanner",
) -> tuple[
    Any,
    int,
    tuple[str, ...],
    dict[str, int],
    dict[str, tuple[str, ...]],
    tuple[tuple[str, dict[str, Any]], ...],
]:
    """The plan of a pipeline, the estimated size and index names of every
    collection it reads, and any `$lookup` sub-pipeline plans, all under the
    time limit of the policy. The rows of the collection and of each joined
    one are scoped by their models (`with_deleted` shows the rows a soft
    delete marked); `stages` are the stages of the client."""

    def scoped(name: str) -> FindMany[Any]:
        return scoped_find(
            database.raw,
            models[name],
            {},
            with_deleted=with_deleted,
            max_time_ms=policy.max_time_ms,
        )

    plan = (
        await scoped(collection)
        .aggregate(list(stages))
        .explain(verbosity=verbosity)
    )
    extra_plans: list[tuple[str, dict[str, Any]]] = []
    for foreign, sub_stages in _lookup_subpipelines(stages):
        try:
            sub_plan = (
                await scoped(foreign).aggregate(list(sub_stages)).explain()
            )
        except OperationFailure:
            sub_plan = {
                "queryPlanner": {
                    "namespace": f"{database.name}.{foreign}",
                    "winningPlan": {"stage": "COLLSCAN"},
                }
            }
        extra_plans.append((foreign, sub_plan))

    all_collections = dict.fromkeys([collection, *pipeline_sources(stages)])

    collection_documents: dict[str, int] = {}
    collection_indexes: dict[str, tuple[str, ...]] = {}
    with pymongo.timeout(policy.max_time_ms / 1000):
        for name in all_collections:
            (
                collection_documents[name],
                collection_indexes[name],
            ) = await _size_and_indexes(database, models[name])
    return (
        plan,
        collection_documents[collection],
        collection_indexes[collection],
        collection_documents,
        collection_indexes,
        tuple(extra_plans),
    )


async def write_cost(
    database: Database,
    policy: Policy,
    collection: str,
    model: type[Document],
    query: FindMany[Any],
    operation: str,
) -> Cost:
    """How the server would find the documents a write is about: `query` is
    the query of the model of the collection that selects them."""
    plan = await query.explain()
    with pymongo.timeout(policy.max_time_ms / 1000):
        documents, indexes = await _size_and_indexes(database, model)
    cost = assess(
        parse_explain(plan),
        documents=documents,
        available=indexes,
        warn_at=policy.scan_warn_docs,
    )
    refuse_full_scan(
        cost,
        max_docs=policy.max_scan_docs,
        collection=collection,
        indexes=indexes,
        action=f"the filter of this {operation}",
        way_out="so the write does not read the whole collection",
    )
    return cost
