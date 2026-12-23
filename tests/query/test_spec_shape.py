"""The shape of a query: a collection and an aggregation pipeline (a query is
plain MongoDB: `{"collection": "orders", "pipeline": [...]}`). Only the shape
is checked here, and which collections the pipeline reads; what the pipeline
may do is decided by the gate in the data service (docs/batteries/mcp.md
"What the client gets": the `query` tool; docs/batteries/admin-data.md "The
Query page")."""

import pytest

from beanie.exceptions import QueryError
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit


def test_a_query_has_a_collection_and_a_pipeline():
    query = parse_query(
        {
            "collection": "orders",
            "pipeline": [{"$match": {"plan": "pro"}}, {"$count": "total"}],
        }
    )
    assert query.collection == "orders"
    assert query.pipeline == [
        {"$match": {"plan": "pro"}},
        {"$count": "total"},
    ]
    assert query.limit is None
    assert query.reads == ("orders",)


def test_the_pipeline_may_be_left_out():
    assert parse_query({"collection": "orders"}).pipeline == []


def test_a_limit_is_kept():
    assert parse_query({"collection": "orders", "limit": 5}).limit == 5


def test_the_parsed_pipeline_is_a_copy():
    data = {"collection": "orders", "pipeline": [{"$match": {"plan": "pro"}}]}
    query = parse_query(data)
    data["pipeline"][0]["$match"]["plan"] = "free"
    assert query.pipeline == [{"$match": {"plan": "pro"}}]


def test_to_dict_says_what_was_read():
    query = parse_query({"collection": "orders", "pipeline": [], "limit": 3})
    assert query.to_dict() == {
        "collection": "orders",
        "pipeline": [],
        "reads": ["orders"],
        "limit": 3,
    }


@pytest.mark.parametrize(
    "stage",
    [
        {"$lookup": {"from": "customers", "as": "buyer", "pipeline": []}},
        {"$graphLookup": {"from": "customers", "as": "buyer"}},
        {"$unionWith": "customers"},
        {"$unionWith": {"coll": "customers", "pipeline": []}},
    ],
)
def test_joined_collections_are_listed_as_read(stage):
    query = parse_query({"collection": "orders", "pipeline": [stage]})
    assert query.reads == ("orders", "customers")


def test_collections_in_sub_pipelines_are_found():
    query = parse_query(
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$lookup": {
                        "from": "customers",
                        "as": "buyer",
                        "pipeline": [
                            {"$unionWith": "regions"},
                            {"$lookup": {"from": "orders", "as": "history"}},
                        ],
                    }
                },
                {"$facet": {"paid": [{"$unionWith": "plans"}]}},
            ],
        }
    )
    assert query.reads == ("orders", "customers", "regions", "plans")


def test_reads_and_sampling_come_from_the_whole_pipeline():
    query = parse_query(
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$lookup": {
                        "from": "customers",
                        "pipeline": [{"$sample": {"size": 1}}],
                    }
                },
                {"$unionWith": "archive"},
            ],
        }
    )
    assert query.reads == ("orders", "customers", "archive")
    assert query.sampled is True


def test_sampling_is_noticed_anywhere():
    plain = parse_query({"collection": "orders", "pipeline": [{"$limit": 1}]})
    sampled = parse_query(
        {"collection": "orders", "pipeline": [{"$sample": {"size": 3}}]}
    )
    nested = parse_query(
        {
            "collection": "orders",
            "pipeline": [
                {"$facet": {"some": [{"$sample": {"size": 3}}]}},
            ],
        }
    )
    assert not plain.sampled
    assert sampled.sampled
    assert nested.sampled


@pytest.mark.parametrize(
    "data, message",
    [
        ("orders", "object"),
        ({}, "collection"),
        ({"collection": ""}, "collection"),
        ({"collection": 5}, "collection"),
        ({"collection": "orders", "pipeline": {"$match": {}}}, "list"),
        ({"collection": "orders", "pipeline": ["$match"]}, r"pipeline\[0\]"),
        (
            {
                "collection": "orders",
                "pipeline": [{"$match": {}, "$limit": 1}],
            },
            r"pipeline\[0\].*one",
        ),
        ({"collection": "orders", "pipeline": [{}]}, r"pipeline\[0\].*one"),
        ({"collection": "orders", "limit": 0}, "limit"),
        ({"collection": "orders", "limit": True}, "limit"),
        ({"collection": "orders", "limit": "5"}, "limit"),
    ],
)
def test_a_bad_shape_says_where(data, message):
    with pytest.raises(QueryError, match=message):
        parse_query(data)


def test_an_unknown_key_suggests_a_close_one():
    with pytest.raises(QueryError, match="did you mean 'pipeline'"):
        parse_query({"collection": "orders", "pipelines": []})


def test_the_old_steps_shape_is_explained():
    with pytest.raises(QueryError, match="pipeline"):
        parse_query({"from": "orders", "steps": [{"count": "total"}]})


def test_a_stage_error_names_its_position():
    with pytest.raises(QueryError) as caught:
        parse_query({"collection": "orders", "pipeline": [{"$match": {}}, 5]})
    assert caught.value.path == "pipeline[1]"


def test_show_is_a_hint_that_is_kept_and_never_changes_the_pipeline():
    shown = parse_query(
        {
            "collection": "orders",
            "pipeline": [{"$limit": 1}],
            "show": {"as": "bars", "x": "plan", "y": "total"},
        }
    )
    assert shown.show == {"as": "bars", "x": "plan", "y": "total"}
    assert shown.pipeline == [{"$limit": 1}]
    assert shown.to_dict()["show"] == shown.show
    assert shown.stored()["show"] == shown.show
    assert parse_query(
        {"collection": "orders", "show": {"as": "table"}}
    ).show == {"as": "table"}


@pytest.mark.parametrize(
    "show, message",
    [
        ("bars", "object"),
        ({"as": "pie"}, "table, documents, bars, line"),
        ({"as": "bars", "x": "plan"}, "needs y"),
        ({"as": "table", "x": "plan"}, "no x or y"),
        ({"as": "line", "x": "plan", "y": 1}, "name of a field"),
        ({"as": "table", "colour": "red"}, "unknown key"),
    ],
)
def test_a_bad_show_says_what_is_wrong(show, message):
    with pytest.raises(QueryError, match=message):
        parse_query({"collection": "orders", "show": show})
