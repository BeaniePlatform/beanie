"""
Run a query through the data service.

The query is costed with the server's own plan, then executed by
`DataService.aggregate`, so the policy, limits and audit all
apply. The answer carries the pipeline that ran, the cost, and whether it is
exact.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from beanie.exceptions import MalformedQueryError
from beanie.platform.access._service import DataService, Page
from beanie.platform.explore._cost import (
    Cost,
    ExplainStats,
    evaluate_collection_scans,
    parse_collection_plans,
    parse_explain_stats,
)
from beanie.platform.explore._spec import (
    Query,
    parse_query,
    require_query_size,
)

# Operators of a pipeline that need MongoDB 7.0.
_SEVEN_ONLY = ("$median", "$percentile")


def _seven_only_operators(node: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key in _SEVEN_ONLY:
                found.add(key)
            found |= _seven_only_operators(value)
    elif isinstance(node, list | tuple):
        for item in node:
            found |= _seven_only_operators(item)
    return found


def _check_server_supports(
    pipeline: Any, version: tuple[int, ...] | None
) -> None:
    """Say so before the call when the server is too old for an operator,
    instead of passing on the server's `unknown group operator` error."""
    if version is None or version >= (7, 0):
        return
    found = _seven_only_operators(pipeline)
    if found:
        shown = ".".join(str(part) for part in version)
        raise MalformedQueryError(
            f"{', '.join(sorted(found))} needs MongoDB 7.0, this server is "
            f"{shown}",
            hint="Leave the median and percentiles out, or run the query on "
            "MongoDB 7.0 or newer.",
        )


@dataclass(frozen=True, slots=True)
class QueryResult:
    page: Page
    query: Query
    cost: Cost | None = None
    explain: ExplainStats | None = None

    @property
    def exact(self) -> bool:
        return not self.query.sampled and not self.page.truncated

    def to_dict(self) -> dict[str, Any]:
        data = self.page.to_dict()
        data["exact"] = self.exact
        data["warnings"] = [
            *(self.cost.warnings if self.cost else ()),
            *self.page.warnings,
        ]
        data["query"] = self.query.to_dict()
        if self.cost:
            data["cost"] = self.cost.to_dict()
        return data


class QueryRunner:
    def __init__(
        self,
        service: DataService,
        *,
        server_version: tuple[int, ...] | None = None,
        check_cost: bool = True,
    ) -> None:
        self.service = service
        self.check_cost = check_cost
        self._version = server_version

    async def server_version(self) -> tuple[int, ...] | None:
        if self._version is not None:
            return self._version
        return await self.service.server_version() or None

    async def plan(
        self,
        query: Mapping[str, Any],
        *,
        with_deleted: bool = False,
        execution_stats: bool = False,
    ) -> QueryResult:
        """Cost a query without running it; `with_deleted` counts the rows a
        soft delete marked, as `run` does. When `execution_stats=True`, asks
        MongoDB for `executionStats` verbosity so real timing and stage stats
        are returned for Visual Explain."""
        require_query_size(query)
        parsed = parse_query(query)
        cost: Cost | None = None
        stats: ExplainStats | None = None
        if self.check_cost or execution_stats:
            cost, stats = await self._cost_and_stats(
                parsed, with_deleted, execution_stats=execution_stats
            )
            if not self.check_cost:
                cost = None
        return QueryResult(Page([], 0), parsed, cost, explain=stats)

    async def run(
        self, query: Mapping[str, Any], *, with_deleted: bool = False
    ) -> QueryResult:
        require_query_size(query)
        parsed = parse_query(query)
        _check_server_supports(parsed.pipeline, await self.server_version())
        cost = (
            await self._cost(parsed, with_deleted) if self.check_cost else None
        )
        page = await self.service.aggregate(
            parsed.collection,
            parsed.pipeline,
            limit=parsed.limit,
            with_deleted=with_deleted,
        )
        return QueryResult(page, parsed, cost)

    async def _cost(self, query: Query, with_deleted: bool) -> Cost:
        cost, _ = await self._cost_and_stats(
            query, with_deleted, execution_stats=False
        )
        return cost

    async def _cost_and_stats(
        self,
        query: Query,
        with_deleted: bool,
        *,
        execution_stats: bool,
    ) -> tuple[Cost, ExplainStats | None]:
        policy = self.service.policy
        explained = await self.service.explain(
            query.collection,
            query.pipeline,
            with_deleted=with_deleted,
            verbosity="executionStats" if execution_stats else "queryPlanner",
        )
        scans = list(
            parse_collection_plans(explained.plan, primary=query.collection)
        )
        for foreign, foreign_plan in explained.extra_plans:
            scans.extend(parse_collection_plans(foreign_plan, primary=foreign))
        counts = {
            query.collection: explained.documents,
            **explained.collection_documents,
        }
        indexes = {
            query.collection: explained.indexes,
            **explained.collection_indexes,
        }
        cost = evaluate_collection_scans(
            scans,
            primary=query.collection,
            documents=counts,
            available=indexes,
            warn_at=policy.scan_warn_docs,
            max_docs=policy.max_scan_docs,
            action="the query",
            way_out="or sample the data",
        )
        stats = (
            parse_explain_stats(explained.plan) if execution_stats else None
        )
        return cost, stats
