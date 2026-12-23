"""
The figures of one field of a collection: how complete it is, its types, its
most common values and, for numbers, the spread. Everything is asked of the
server with ordinary aggregations through the data service, so limits and
privileges apply. A large collection is read through a sample.
"""

from __future__ import annotations

import itertools
import math
from decimal import Decimal
from typing import Any

from bson import Decimal128
from markupsafe import Markup

from beanie import charts
from beanie._cells import describe
from beanie._numbers import number_of
from beanie.platform.access._service import DataService
from beanie.platform.admin._common import capped
from beanie.platform.admin._numbers import plain_number

SAMPLE_ABOVE = 50_000
SAMPLE_SIZE = 10_000
TOP_VALUES = 10
BUCKETS = 10
NUMERIC = frozenset({"int", "long", "double", "decimal"})


async def compute_stats(
    service: DataService,
    collection: str,
    field: str,
    *,
    sample_above: int = SAMPLE_ABOVE,
    sample_size: int = SAMPLE_SIZE,
) -> dict[str, Any]:
    estimated = await service.estimated_count(collection)
    sampled = estimated is not None and estimated > sample_above
    head = await _sample(service, collection, sample_size) if sampled else []
    ref = "$" + field
    kinds = (
        await service.aggregate(
            collection,
            [
                *head,
                {"$group": {"_id": {"$type": ref}, "n": {"$sum": 1}}},
                {"$sort": {"n": -1}},
            ],
            limit=capped(service, 50),
        )
    ).documents
    total = sum(k["n"] for k in kinds)
    missing = sum(k["n"] for k in kinds if k["_id"] == "missing")
    nulls = sum(k["n"] for k in kinds if k["_id"] == "null")
    mix = [
        {
            "type": k["_id"],
            "n": k["n"],
            "share": 100 * k["n"] / total if total else 0.0,
        }
        for k in kinds
    ]
    top = (
        await service.aggregate(
            collection,
            [
                *head,
                {"$group": {"_id": ref, "n": {"$sum": 1}}},
                # equal counts are listed by value: a tie has no order of
                # its own, and the cut below could pick other values each time
                {"$sort": {"n": -1, "_id": 1}},
                {"$limit": TOP_VALUES},
            ],
            limit=capped(service, TOP_VALUES),
        )
    ).documents
    values = [
        {
            "cell": describe(t["_id"], table=True),
            "n": t["n"],
            "share": 100 * t["n"] / total if total else 0.0,
        }
        for t in top
    ]
    spread = None
    if any(k["_id"] in NUMERIC for k in kinds):
        spread = await spread_of(service, collection, ref, head)
    return {
        "field": field,
        "total": total,
        "present": total - missing,
        "present_share": 100 * (total - missing) / total if total else 0.0,
        "nulls": nulls,
        "sampled": sampled,
        "sample_size": sample_size,
        "mix": mix,
        "common": values,
        "spread": spread,
    }


async def _sample(
    service: DataService, collection: str, size: int
) -> list[dict[str, Any]]:
    """The stages that keep one sample for every query of the page: the ids
    are drawn once (each `$sample` of its own would draw other documents)."""
    drawn = (
        await service.aggregate(
            collection,
            [{"$sample": {"size": size}}, {"$project": {"_id": 1}}],
            limit=capped(service, size),
        )
    ).documents
    return [{"$match": {"_id": {"$in": [d["_id"] for d in drawn]}}}]


def _lower_float(value: Any) -> float | None:
    """The float at or below a number: the nearest float may lie above a long
    or a long decimal, and `$bucket` would not count the lowest values."""
    low = number_of(value)
    if low is None:
        return None
    exact = value.to_decimal() if isinstance(value, Decimal128) else value
    if Decimal(low) > Decimal(exact):
        return math.nextafter(low, -math.inf)
    return low


def bucket_edges(low: float, high: float) -> list[float]:
    """
    The boundaries of the histogram: strictly ascending, the last one above
    `high` (a bucket holds its lower boundary, not its upper), so $bucket
    accepts them. The usual number of buckets; one bucket when the numbers do
    not spread (a constant field) or the step is lost in the precision of a
    float. None at all (an empty list) when a boundary is not a finite
    number: not a number, infinity, or the largest float, which has nothing
    above it.
    """
    if not (math.isfinite(low) and math.isfinite(high)):
        return []
    top = math.nextafter(high, math.inf)
    if not math.isfinite(top):
        return []
    step = (high - low) / BUCKETS
    edges = [low + step * i for i in range(BUCKETS)] if step > 0 else [low]
    edges.append(top)
    if not all(a < b for a, b in itertools.pairwise(edges)):
        edges = [low, top]
    return edges


async def _histogram(
    service: DataService,
    collection: str,
    ref: str,
    head: list[dict[str, Any]],
    only: dict[str, Any],
    edges: list[float],
) -> list[dict[str, Any]]:
    """How many numbers fall between each two boundaries."""
    buckets = len(edges) - 1
    counted = (
        await service.aggregate(
            collection,
            [
                *head,
                only,
                {
                    "$bucket": {
                        "groupBy": ref,
                        "boundaries": edges,
                        "default": "other",
                    }
                },
            ],
            limit=capped(service, buckets + 2),
        )
    ).documents
    counts = [0] * buckets
    for entry in counted:
        lower = entry["_id"]
        if lower == "other":
            continue
        index = min(range(buckets), key=lambda i: abs(edges[i] - float(lower)))
        counts[index] += entry["count"]
    biggest = max(counts, default=0)
    return [
        {
            "label": f"{plain_number(edges[i])} to {plain_number(edges[i + 1])}",
            "count": counts[i],
            "share": 100 * counts[i] / biggest if biggest else 0,
        }
        for i in range(buckets)
    ]


def _histogram_chart(histogram: list[dict[str, Any]]) -> Markup | None:
    """Render the histogram buckets with `beanie.charts.barh`."""
    if not histogram:
        return None
    chart = charts.barh(
        {
            "bucket": [bucket["label"] for bucket in histogram],
            "documents": [bucket["count"] for bucket in histogram],
        },
        "bucket",
        "documents",
        width=640,
        height=max(200, 32 * len(histogram) + 80),
    )
    return Markup(chart.html(id="field-stats-histogram"))


async def spread_of(
    service: DataService,
    collection: str,
    ref: str,
    head: list[dict[str, Any]],
) -> dict[str, Any]:
    only = {"$match": {"$expr": {"$isNumber": ref}}}
    accumulators: dict[str, Any] = {
        "min": {"$min": ref},
        "max": {"$max": ref},
        "avg": {"$avg": ref},
    }
    version = await service.server_version()
    percentiles_known = version >= (7, 0)
    if percentiles_known:
        accumulators["percentiles"] = {
            "$percentile": {
                "input": ref,
                "p": [0.5, 0.9, 0.99],
                "method": "approximate",
            }
        }
    summary = (
        await service.aggregate(
            collection,
            [*head, only, {"$group": {"_id": None, **accumulators}}],
            limit=1,
        )
    ).documents
    figures = summary[0] if summary else {}
    lowest, highest = figures.get("min"), figures.get("max")
    edges: list[float] = []
    low = _lower_float(lowest)
    high = number_of(highest)
    if low is not None and high is not None:
        edges = bucket_edges(low, high)
    histogram = (
        await _histogram(service, collection, ref, head, only, edges)
        if edges
        else []
    )
    percentiles = figures.get("percentiles") or []
    labelled = []
    for name, value in zip(
        ("median", "90th percentile", "99th percentile"),
        percentiles,
        strict=False,
    ):
        labelled.append((name, describe(value).text))
    return {
        "min": describe(figures.get("min")).text,
        "max": describe(figures.get("max")).text,
        "avg": describe(figures.get("avg")).text,
        "percentiles": labelled,
        # the median and the percentiles are an aggregation of MongoDB 7.0
        "percentiles_missing": not percentiles_known,
        "histogram": histogram,
        "histogram_chart": _histogram_chart(histogram),
    }
