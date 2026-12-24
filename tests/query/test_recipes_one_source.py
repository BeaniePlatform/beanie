"""A built-in recipe has one source: its Frame code text. The query that
`expand` produces is what `read_code` makes of that text, so the text shown to
a client, the pipeline that runs, and the text printed back from that pipeline
describe the same query without `raw_stage`.

`REFERENCE_PIPELINES` holds the reference aggregation pipelines for every
built-in recipe; their rows are compared against the expanded recipes on a real
MongoDB collection."""

import datetime
import json

import pytest

from beanie.platform.explore._code import read_code
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._recipes import (
    Recipe,
    RecipeBook,
    builtin_recipes,
)
from beanie.platform.explore._spec import parse_query
from tests.support.database import require_server_version, scratch_database

pytestmark = pytest.mark.feature

BOOK = builtin_recipes()
NAMES = BOOK.names()

REFERENCE_PIPELINES = {
    "distinct_count": (
        {"collection": "orders", "field": "customer_id"},
        [{"$group": {"_id": "$customer_id"}}, {"$count": "distinct"}],
    ),
    "duplicates": (
        {"collection": "orders", "field": "email"},
        [
            {"$group": {"_id": "$email", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$match": {"count": {"$gt": 1}}},
            {"$limit": 20},
            {"$project": {"_id": 0, "value": "$_id", "count": 1}},
        ],
    ),
    "histogram": (
        {"collection": "orders", "field": "amount"},
        [
            {
                "$bucketAuto": {
                    "groupBy": "$amount",
                    "buckets": 10,
                    "output": {"count": {"$sum": 1}},
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "bucket_min": "$_id.min",
                    "bucket_max": "$_id.max",
                    "count": "$count",
                }
            },
        ],
    ),
    "missing_rate": (
        {"collection": "orders", "field": "email"},
        [
            {
                "$group": {
                    "_id": None,
                    "total": {"$sum": 1},
                    "missing": {
                        "$sum": {
                            "$cond": [
                                {
                                    "$in": [
                                        {"$type": "$email"},
                                        ["missing", "null"],
                                    ]
                                },
                                1,
                                0,
                            ]
                        }
                    },
                    "missing_rate": {
                        "$avg": {
                            "$cond": [
                                {
                                    "$in": [
                                        {"$type": "$email"},
                                        ["missing", "null"],
                                    ]
                                },
                                1,
                                0,
                            ]
                        }
                    },
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "total": 1,
                    "missing": 1,
                    "missing_rate": 1,
                }
            },
        ],
    ),
    "numeric_summary": (
        {"collection": "orders", "field": "amount"},
        [
            {
                "$group": {
                    "_id": None,
                    "n": {"$sum": 1},
                    "min": {"$min": "$amount"},
                    "max": {"$max": "$amount"},
                    "avg": {"$avg": "$amount"},
                    "std": {"$stdDevSamp": "$amount"},
                }
            },
            {"$project": {"_id": 0}},
        ],
    ),
    "per_period": (
        {"collection": "orders", "field": "created_at"},
        [
            {
                "$group": {
                    "_id": {
                        "$dateTrunc": {"date": "$created_at", "unit": "month"}
                    },
                    "count": {"$sum": 1},
                }
            },
            {"$sort": {"_id": 1}},
            {"$project": {"_id": 0, "period": "$_id", "count": 1}},
        ],
    ),
    "percentiles": (
        {"collection": "orders", "field": "amount"},
        [
            {
                "$group": {
                    "_id": None,
                    "median": {
                        "$median": {
                            "input": "$amount",
                            "method": "approximate",
                        }
                    },
                    "p": {
                        "$percentile": {
                            "input": "$amount",
                            "p": [0.9, 0.99],
                            "method": "approximate",
                        }
                    },
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "median": 1,
                    "p90": {"$arrayElemAt": ["$p", 0]},
                    "p99": {"$arrayElemAt": ["$p", 1]},
                }
            },
        ],
    ),
    "recent": (
        {"collection": "orders", "field": "created_at"},
        [{"$sort": {"created_at": -1}}, {"$limit": 10}],
    ),
    "sample_docs": ({"collection": "orders"}, [{"$sample": {"size": 5}}]),
    "top_values": (
        {"collection": "orders", "field": "status"},
        [
            {"$group": {"_id": "$status", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$limit": 10},
            {"$project": {"_id": 0, "value": "$_id", "count": 1}},
        ],
    ),
    "type_mix": (
        {"collection": "orders", "field": "amount"},
        [
            {"$group": {"_id": {"$type": "$amount"}, "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$project": {"_id": 0, "type": "$_id", "count": 1}},
        ],
    ),
}


def _arguments(name: str) -> dict[str, object]:
    return {**BOOK.get(name).example, "collection": "orders"}


MORE = [
    ("top_values", {"field": "customer.id", "n": 3}),
    ("per_period", {"field": "created_at", "unit": "week"}),
    ("histogram", {"field": "amount", "buckets": 4}),
    ("duplicates", {"field": "email", "n": 2}),
    ("recent", {"field": "created_at", "n": 7}),
    ("sample_docs", {"n": 2}),
]


@pytest.mark.parametrize("name", NAMES)
def test_the_pipeline_of_a_recipe_is_what_its_text_makes(name: str):
    arguments = _arguments(name)
    query = read_code(BOOK.python(name, arguments))
    expanded = BOOK.expand(name, arguments)
    assert expanded == {
        "collection": "orders",
        "pipeline": query.pipeline,
    }


@pytest.mark.parametrize("name,extra", MORE)
def test_it_holds_for_other_arguments_too(name: str, extra: dict[str, object]):
    arguments = {"collection": "orders", **extra}
    query = read_code(BOOK.python(name, arguments))
    assert BOOK.expand(name, arguments)["pipeline"] == query.pipeline


@pytest.mark.parametrize("name", NAMES)
def test_the_template_shown_by_describe_filled_with_plain_names_is_the_query(
    name: str,
):
    arguments = _arguments(name)
    described = BOOK.describe(name)
    data_only = RecipeBook()
    data_only.add(Recipe.from_dict({**described, "python": ""}))
    expanded_from_template = data_only.expand(name, arguments)
    expanded_from_text = BOOK.expand(name, arguments)
    assert expanded_from_template == expanded_from_text
    assert (
        read_code(data_only.python(name, arguments)).pipeline
        == expanded_from_text["pipeline"]
    )


@pytest.mark.parametrize("name", NAMES)
def test_the_text_printed_from_the_pipeline_has_no_raw_stage(name: str):
    """Also covers the recipes whose stages hold expressions
    (`When`, `IsNull`, `Op`, `Median`, `Quantile`, `At`)."""
    expanded = BOOK.expand(name, _arguments(name))
    printed = to_python(parse_query(expanded))
    assert "raw_stage" not in printed
    assert read_code(printed).pipeline == expanded["pipeline"]


@pytest.fixture
async def shop():
    async with scratch_database("recipes_src") as database:
        base = datetime.datetime(2026, 1, 1)
        await database["orders"].insert_many(
            [
                {
                    "status": ["paid", "new", "void"][index % 3],
                    "created_at": base + datetime.timedelta(days=index * 7),
                    "email": (
                        None
                        if index % 5 == 0
                        else f"user{index % 11}@example.com"
                    ),
                    "amount": float((index * 37) % 101),
                    "customer_id": index % 9,
                }
                for index in range(60)
            ]
        )
        await database["orders"].insert_many(
            [
                {"status": "paid"},
                {"status": "new", "amount": "text", "email": None},
            ]
        )
        yield database


async def _rows(database, pipeline):
    cursor = await database["orders"].aggregate(pipeline)
    return json.loads(json.dumps(await cursor.to_list(), default=str))


def _canonical(rows):
    return sorted(json.dumps(row, sort_keys=True) for row in rows)


@pytest.mark.parametrize("name", NAMES)
async def test_the_rows_are_the_rows_the_recipe_gave_before(shop, name: str):
    if name == "percentiles":
        await require_server_version(shop.client, (7, 0))
    arguments, reference = REFERENCE_PIPELINES[name]
    want = await _rows(shop, reference)
    got = await _rows(shop, BOOK.expand(name, arguments)["pipeline"])
    if name == "sample_docs":
        assert len(got) == len(want) == 5
    else:
        assert _canonical(got) == _canonical(want)
