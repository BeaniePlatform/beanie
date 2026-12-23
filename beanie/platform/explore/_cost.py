"""
What a query will cost, from the server's own plan.

`explain` says whether a pipeline reads the whole collection or goes through
an index. Reading all of a big collection is reported with the indexes that
exist, so the question can be rephrased, and a policy can refuse it.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass
from typing import Any

from beanie.exceptions import PolicyError


@dataclass(frozen=True, slots=True)
class Plan:
    """How the server reads the data: `collection`, `index` or `unknown`."""

    scan: str
    indexes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExplainStage:
    """One execution stage in a MongoDB explain plan."""

    name: str
    n_returned: int | None = None
    time_ms: int | None = None
    index_name: str | None = None


@dataclass(frozen=True, slots=True)
class ExplainStats:
    """Structured execution statistics extracted from a MongoDB explain reply."""

    scan: str
    execution_time_ms: int | None
    docs_examined: int | None
    keys_examined: int | None
    n_returned: int | None
    indexes: tuple[str, ...]
    in_memory_sort: bool
    stages: tuple[ExplainStage, ...]
    raw: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class CollectionScan:
    """One collection's scan plan extracted from a MongoDB explain reply."""

    collection: str
    scan: str
    indexes: tuple[str, ...] = ()
    limit: int | None = None


@dataclass(frozen=True, slots=True)
class Cost:
    scan: str
    indexes: tuple[str, ...]
    documents: int
    _: KW_ONLY
    expensive: bool
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "scan": self.scan,
            "indexes": list(self.indexes),
            "documents": self.documents,
            "expensive": self.expensive,
            "warnings": list(self.warnings),
        }


def plan_nodes(node: Any) -> Iterator[Mapping[str, Any]]:
    """Every object of an explain reply, each before the ones inside it."""
    if isinstance(node, Mapping):
        yield node
        for value in node.values():
            yield from plan_nodes(value)
    elif isinstance(node, list | tuple):
        for item in node:
            yield from plan_nodes(item)


def _winning_plans(node: Any) -> list[Any]:
    found: list[Any] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "winningPlan":
                found.append(value)
            else:
                found.extend(_winning_plans(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_winning_plans(item))
    return found


def parse_explain(explain: Mapping[str, Any]) -> Plan:
    """Read the winning plans out of an `explain` reply."""
    stages: list[str] = []
    indexes: list[str] = []
    for node in plan_nodes(_winning_plans(explain)):
        stage = node.get("stage")
        if isinstance(stage, str):
            stages.append(stage)
        name = node.get("indexName")
        if isinstance(name, str) and name not in indexes:
            indexes.append(name)
    if "COLLSCAN" in stages:
        return Plan("collection", tuple(indexes))
    if "IXSCAN" in stages or indexes:
        return Plan("index", tuple(indexes))
    return Plan("unknown")


_IN_MEMORY_SORT_STAGES = frozenset({"SORT", "SORT_DEFAULT", "SORT_SIMPLE"})


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _first_mapping(node: Any, key: str) -> Mapping[str, Any] | None:
    for item in plan_nodes(node):
        found = item.get(key)
        if isinstance(found, Mapping):
            return found
    return None


def _collect_stage_tree(
    node: Mapping[str, Any], out: list[ExplainStage]
) -> None:
    """Walk MongoDB's nested `inputStage`/`inputStages` from leaf to root so
    the returned list follows actual data flow (e.g. IXSCAN -> FETCH -> SORT -> LIMIT)."""
    for child in _child_stages(node):
        _collect_stage_tree(child, out)
    stage = node.get("stage")
    if isinstance(stage, str):
        idx = node.get("indexName")
        out.append(
            ExplainStage(
                name=stage,
                n_returned=_int_or_none(node.get("nReturned")),
                time_ms=_int_or_none(node.get("executionTimeMillisEstimate")),
                index_name=idx if isinstance(idx, str) else None,
            )
        )


def parse_explain_stats(explain: Mapping[str, Any]) -> ExplainStats:
    """Extract Visual Explain KPIs and stage flow from a MongoDB explain reply
    (works for both top-level `executionStats` and aggregation `stages` replies)."""
    plan = parse_explain(explain)
    exec_stats = _first_mapping(explain, "executionStats")
    stages: list[ExplainStage] = []

    if exec_stats is not None:
        exec_root = exec_stats.get("executionStages")
        if isinstance(exec_root, Mapping):
            _collect_stage_tree(exec_root, stages)
    if not stages:
        for winning in _winning_plans(explain):
            root = _plan_root(winning)
            if root is not None:
                _collect_stage_tree(root, stages)
                break

    # Aggregation pipeline stages after `$cursor` (e.g. `$group`, `$sort`, `$limit`)
    agg_returned: int | None = None
    agg_time_ms: int | None = None
    agg_in_memory_sort = False
    raw_stages = explain.get("stages")
    if isinstance(raw_stages, list):
        for entry in raw_stages:
            if not isinstance(entry, Mapping) or "$cursor" in entry:
                continue
            stage_name = next(
                (k for k in entry if isinstance(k, str) and k.startswith("$")),
                None,
            )
            if stage_name is None:
                continue
            n_ret = _int_or_none(entry.get("nReturned"))
            t_ms = _int_or_none(entry.get("executionTimeMillisEstimate"))
            stages.append(
                ExplainStage(name=stage_name, n_returned=n_ret, time_ms=t_ms)
            )
            if n_ret is not None:
                agg_returned = n_ret
            if t_ms is not None:
                agg_time_ms = t_ms
            if stage_name == "$sort":
                agg_in_memory_sort = True

    exec_time = (
        _int_or_none(exec_stats.get("executionTimeMillis"))
        if exec_stats is not None
        else None
    )
    if exec_time is None and agg_time_ms is not None:
        exec_time = agg_time_ms
    docs_examined = (
        _int_or_none(exec_stats.get("totalDocsExamined"))
        if exec_stats is not None
        else None
    )
    keys_examined = (
        _int_or_none(exec_stats.get("totalKeysExamined"))
        if exec_stats is not None
        else None
    )
    n_returned = (
        agg_returned
        if agg_returned is not None
        else (
            _int_or_none(exec_stats.get("nReturned"))
            if exec_stats is not None
            else None
        )
    )
    in_memory_sort = agg_in_memory_sort or any(
        s.name in _IN_MEMORY_SORT_STAGES for s in stages
    )
    return ExplainStats(
        scan=plan.scan,
        execution_time_ms=exec_time,
        docs_examined=docs_examined,
        keys_examined=keys_examined,
        n_returned=n_returned,
        indexes=plan.indexes,
        in_memory_sort=in_memory_sort,
        stages=tuple(stages),
        raw=explain,
    )


def assess(
    plan: Plan,
    *,
    documents: int,
    available: Collection[str],
    warn_at: int,
) -> Cost:
    expensive = plan.scan == "collection" and documents >= warn_at
    warnings: list[str] = []
    if expensive:
        message = (
            f"this reads all {documents} documents of the collection "
            "(no index is used)"
        )
        if available:
            message += "; indexes available: " + ", ".join(sorted(available))
        warnings.append(message)
    return Cost(
        plan.scan,
        plan.indexes,
        documents,
        expensive=expensive,
        warnings=tuple(warnings),
    )


def refuse_full_scan(
    cost: Cost,
    *,
    max_docs: int | None,
    collection: str,
    indexes: Collection[str],
    action: str,
    way_out: str,
) -> None:
    """
    Refuse a plan that reads all of a collection bigger than the policy allows.

    `action` starts the message ("the query", "the filter of this update");
    `way_out` ends the hint ("or sample the data").
    """
    if max_docs is None or cost.scan != "collection":
        return
    if cost.documents <= max_docs:
        return
    usable = ", ".join(sorted(indexes))
    raise PolicyError(
        f"{action} reads all {cost.documents} documents of '{collection}', "
        f"more than the {max_docs} this policy allows for a full scan",
        hint="Filter on an indexed field first"
        + (f" ({usable})" if usable else "")
        + f", {way_out}.",
    )


def _collection_from_namespace(namespace: Any, fallback: str) -> str:
    if isinstance(namespace, str) and namespace:
        return namespace.split(".", 1)[1] if "." in namespace else namespace
    return fallback


def _plan_root(winning: Any) -> Mapping[str, Any] | None:
    if not isinstance(winning, Mapping):
        return None
    inner = winning.get("queryPlan")
    if isinstance(inner, Mapping):
        return inner
    return winning


def _child_stages(node: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    children: list[Mapping[str, Any]] = []
    single = node.get("inputStage")
    if isinstance(single, Mapping):
        children.append(single)
    many = node.get("inputStages")
    if isinstance(many, list | tuple):
        children.extend(item for item in many if isinstance(item, Mapping))
    return children


def _collscan_bounds(
    node: Mapping[str, Any], bound: int | None = None
) -> list[int | None]:
    stage = node.get("stage")
    if stage == "COLLSCAN":
        if node.get("filter"):
            return [None]
        return [bound]
    if stage == "LIMIT":
        amount = node.get("limitAmount")
        if isinstance(amount, int) and amount >= 0:
            next_bound = amount if bound is None else min(bound, amount)
        else:
            next_bound = None
    elif stage == "SKIP":
        amount = node.get("skipAmount")
        if bound is not None and isinstance(amount, int) and amount >= 0:
            next_bound = bound + amount
        else:
            next_bound = None
    elif isinstance(stage, str) and stage.startswith("PROJECTION"):
        next_bound = bound
    else:
        next_bound = None
    found: list[int | None] = []
    for child in _child_stages(node):
        found.extend(_collscan_bounds(child, next_bound))
    return found


def _parse_winning_plan(winning: Any, collection: str) -> list[CollectionScan]:
    root = _plan_root(winning)
    if root is None:
        return []
    stages: list[str] = []
    indexes: list[str] = []
    foreign_scans: list[CollectionScan] = []
    for node in plan_nodes(root):
        stage = node.get("stage")
        if stage == "EQ_LOOKUP":
            foreign = _collection_from_namespace(
                node.get("foreignCollection"), ""
            )
            if foreign:
                foreign_index = node.get("indexName")
                if isinstance(foreign_index, str):
                    foreign_scans.append(
                        CollectionScan(foreign, "index", (foreign_index,))
                    )
                else:
                    foreign_scans.append(CollectionScan(foreign, "collection"))
            continue
        if isinstance(stage, str):
            stages.append(stage)
        name = node.get("indexName")
        if isinstance(name, str) and name not in indexes:
            indexes.append(name)

    if "COLLSCAN" in stages:
        bounds = _collscan_bounds(root)
        limit: int | None = (
            sum(b for b in bounds if b is not None)
            if bounds and all(b is not None for b in bounds)
            else None
        )
        main_scan = CollectionScan(
            collection, "collection", tuple(indexes), limit
        )
    elif "IXSCAN" in stages or indexes:
        main_scan = CollectionScan(collection, "index", tuple(indexes))
    else:
        main_scan = CollectionScan(collection, "unknown")
    return [main_scan, *foreign_scans]


def _query_planners(node: Any) -> Iterator[Mapping[str, Any]]:
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key == "queryPlanner" and isinstance(value, Mapping):
                yield value
            else:
                yield from _query_planners(value)
    elif isinstance(node, list | tuple):
        for item in node:
            yield from _query_planners(item)


def parse_collection_plans(
    explain: Mapping[str, Any], *, primary: str
) -> tuple[CollectionScan, ...]:
    """Read per-collection winning plans out of an `explain` reply."""
    scans: list[CollectionScan] = []
    for planner in _query_planners(explain):
        collection = _collection_from_namespace(
            planner.get("namespace"), primary
        )
        scans.extend(
            _parse_winning_plan(planner.get("winningPlan"), collection)
        )
    return tuple(scans)


def evaluate_collection_scans(
    scans: Sequence[CollectionScan],
    *,
    primary: str,
    documents: Mapping[str, int],
    available: Mapping[str, Collection[str]],
    warn_at: int,
    max_docs: int | None,
    action: str,
    way_out: str,
) -> Cost:
    """Assess every collection scan, refuse any over `max_docs`, and return
    the primary collection's cost with any foreign warnings included."""
    effective_scans = scans if scans else (CollectionScan(primary, "unknown"),)
    primary_cost: Cost | None = None
    extra_warnings: list[str] = []
    foreign_expensive = False
    for scan in effective_scans:
        total = documents.get(scan.collection, 0)
        read_docs = (
            min(total, scan.limit)
            if scan.scan == "collection" and scan.limit is not None
            else total
        )
        avail = available.get(scan.collection, ())
        cost = assess(
            Plan(scan.scan, scan.indexes),
            documents=read_docs,
            available=avail,
            warn_at=warn_at,
        )
        refuse_full_scan(
            cost,
            max_docs=max_docs,
            collection=scan.collection,
            indexes=avail,
            action=action,
            way_out=way_out,
        )
        if primary_cost is None and scan.collection == primary:
            primary_cost = cost
        else:
            if cost.expensive:
                foreign_expensive = True
            extra_warnings.extend(cost.warnings)

    if primary_cost is None:
        primary_cost = assess(
            Plan("unknown"),
            documents=documents.get(primary, 0),
            available=available.get(primary, ()),
            warn_at=warn_at,
        )
    if not extra_warnings and not foreign_expensive:
        return primary_cost
    return Cost(
        primary_cost.scan,
        primary_cost.indexes,
        primary_cost.documents,
        expensive=primary_cost.expensive or foreign_expensive,
        warnings=(*primary_cost.warnings, *extra_warnings),
    )
