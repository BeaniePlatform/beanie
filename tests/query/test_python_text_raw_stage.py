"""Stages that look like a Frame step but are not exactly one
(docs/batteries/admin-data.md "Code instead of a pipeline").

Each recogniser of `to_python` answers "not mine" for a shape it cannot write
with certainty. Such a stage is written with `raw_stage`, so the text always
means the same pipeline (the reader never runs `raw_stage`: the text is for
reading and for copying into a program). One case per way a shape can be
almost right."""

import pytest

from beanie import agg
from beanie.exceptions import MalformedQueryError
from beanie.platform.explore._code import NamedBuilder
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import Query, parse_query

pytestmark = pytest.mark.unit

SORT = {"updated": 1}


def stage(name, body):
    return {name: body}


NEAR_MISSES = {
    # $setWindowFields as a moving average
    "moving: output is not an object": [
        stage("$setWindowFields", {"sortBy": SORT, "output": 5})
    ],
    "moving: two outputs": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {
                    "rating": {
                        "$expMovingAvg": {"input": "$score", "alpha": 0.5}
                    },
                    "stock": {
                        "$expMovingAvg": {"input": "$score", "alpha": 0.5}
                    },
                },
            },
        )
    ],
    "moving: the body is not an object": [
        stage("$setWindowFields", {"sortBy": SORT, "output": {"rating": 5}})
    ],
    "moving: the average has more keys": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {
                    "rating": {
                        "$expMovingAvg": {"input": "$score", "alpha": 0.5},
                        "$sum": "$score",
                    }
                },
            },
        )
    ],
    "moving: the input is an expression": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {
                    "rating": {
                        "$expMovingAvg": {
                            "input": {"$add": ["$score", 1]},
                            "alpha": 0.5,
                        }
                    }
                },
            },
        )
    ],
    "moving: neither alpha nor N": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {"rating": {"$expMovingAvg": {"input": "$score"}}},
            },
        )
    ],
    "moving: partition by an expression": [
        stage(
            "$setWindowFields",
            {
                "partitionBy": {"$add": ["$branch", 1]},
                "sortBy": SORT,
                "output": {
                    "rating": {
                        "$expMovingAvg": {"input": "$score", "alpha": 0.5}
                    }
                },
            },
        )
    ],
    "moving: the sort is not an object": [
        stage(
            "$setWindowFields",
            {
                "sortBy": 5,
                "output": {
                    "rating": {
                        "$expMovingAvg": {"input": "$score", "alpha": 0.5}
                    }
                },
            },
        )
    ],
    # $setWindowFields as a windowed accumulator
    "window: an unknown accumulator": [
        stage(
            "$setWindowFields",
            {"sortBy": SORT, "output": {"rating": {"$weird": "$score"}}},
        )
    ],
    "window: a count is not a column": [
        stage(
            "$setWindowFields",
            {"sortBy": SORT, "output": {"rating": {"$sum": 1}}},
        )
    ],
    "window: the window is not an object": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {"rating": {"$sum": "$score", "window": "all"}},
            },
        )
    ],
    "window: bounds that are not two": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {
                    "rating": {"$sum": "$score", "window": {"documents": [1]}}
                },
            },
        )
    ],
    "window: a unit with documents": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {
                    "rating": {
                        "$sum": "$score",
                        "window": {"documents": [-1, 0], "unit": "day"},
                    }
                },
            },
        )
    ],
    "window: a range with a unit that is not text": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {
                    "rating": {
                        "$sum": "$score",
                        "window": {"range": [-1, 0], "unit": 5},
                    }
                },
            },
        )
    ],
    "window: partition by an expression": [
        stage(
            "$setWindowFields",
            {
                "partitionBy": {"$add": ["$branch", 1]},
                "sortBy": SORT,
                "output": {"rating": {"$sum": "$score"}},
            },
        )
    ],
    "window: two sort keys": [
        stage(
            "$setWindowFields",
            {
                "sortBy": {"updated": 1, "warehouse": 1},
                "output": {"rating": {"$sum": "$score"}},
            },
        )
    ],
    "moving: two sort keys": [
        stage(
            "$setWindowFields",
            {
                "sortBy": {"updated": 1, "warehouse": 1},
                "output": {
                    "rating": {
                        "$expMovingAvg": {"input": "$score", "alpha": 0.5}
                    }
                },
            },
        )
    ],
    "window: range bounds that are not numbers": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {
                    "rating": {
                        "$sum": "$score",
                        "window": {"range": ["rating", 5]},
                    }
                },
            },
        )
    ],
    "window: document bounds that are not numbers": [
        stage(
            "$setWindowFields",
            {
                "sortBy": SORT,
                "output": {
                    "rating": {
                        "$sum": "$score",
                        "window": {"documents": ["rating", 5]},
                    }
                },
            },
        )
    ],
    # $fill
    "fill: the spec is not an object": [stage("$fill", 5)],
    "fill: the sort is not an object": [
        stage("$fill", {"sortBy": 5, "output": {"rating": {"method": "locf"}}})
    ],
    "fill: the output is not an object": [
        stage("$fill", {"sortBy": SORT, "output": 5})
    ],
    "fill: an empty sort": [
        stage(
            "$fill", {"sortBy": {}, "output": {"rating": {"method": "locf"}}}
        )
    ],
    "fill: partition fields that are not a list": [
        stage(
            "$fill",
            {
                "sortBy": SORT,
                "partitionByFields": "branch",
                "output": {"rating": {"method": "locf"}},
            },
        )
    ],
    "fill: not a locf": [
        stage("$fill", {"sortBy": SORT, "output": {"rating": {"value": 0}}})
    ],
    # $densify
    "densify: the field is not text": [
        stage("$densify", {"field": 5, "range": {"step": 1, "bounds": "full"}})
    ],
    "densify: no step": [
        stage("$densify", {"field": "updated", "range": {"bounds": "full"}})
    ],
    "densify: the range is not an object": [
        stage("$densify", {"field": "updated", "range": 5})
    ],
    "densify: partition fields that are not a list": [
        stage(
            "$densify",
            {
                "field": "updated",
                "partitionByFields": "branch",
                "range": {"step": 1, "bounds": "partition"},
            },
        )
    ],
    "densify: bounds that are not plain": [
        stage(
            "$densify",
            {
                "field": "updated",
                "range": {
                    "step": 1,
                    "bounds": [{"$date": "2026-01-01T00:00:00Z"}, 5],
                },
            },
        )
    ],
    "densify: a step that is not a number": [
        stage(
            "$densify",
            {"field": "updated", "range": {"step": "score", "bounds": "full"}},
        )
    ],
    "densify: a step of zero": [
        stage(
            "$densify",
            {"field": "updated", "range": {"step": 0, "bounds": "full"}},
        )
    ],
    "densify: a unit that does not exist": [
        stage(
            "$densify",
            {
                "field": "updated",
                "range": {"step": 1, "unit": "decade", "bounds": "full"},
            },
        )
    ],
    "densify: three bounds": [
        stage(
            "$densify",
            {"field": "updated", "range": {"step": 1, "bounds": [1, 2, 3]}},
        )
    ],
    # $group and $count
    "count: a group of three": [
        stage(
            "$group",
            {"_id": None, "rating": {"$sum": 1}, "stock": {"$sum": 1}},
        )
    ],
    "count: no _id and two names": [
        stage("$group", {"rating": {"$sum": 1}, "stock": {"$sum": 1}})
    ],
    "count: a group that is not the four stages of count": [
        stage("$group", {"_id": None, "tally": {"$sum": 1}}),
        stage("$project", {"_id": 0, "tally": 1}),
    ],
    "group: the group is the last stage": [
        stage("$group", {"_id": "$rating", "tally": {"$sum": 1}})
    ],
    "group: no project after it": [
        stage("$group", {"_id": {"rating": "$rating"}, "tally": {"$sum": 1}}),
        stage("$limit", 1),
    ],
    "group: the key is not an object": [
        stage("$group", {"_id": "$rating", "tally": {"$sum": 1}}),
        stage("$project", {"_id": 0, "tally": 1}),
    ],
    "group: a key that is an expression": [
        stage(
            "$group",
            {
                "_id": {"rating": {"$add": ["$rating", 1]}},
                "tally": {"$sum": 1},
            },
        ),
        stage("$project", {"_id": 0, "rating": "$_id.rating", "tally": 1}),
    ],
    "group: an accumulator that is not known": [
        stage(
            "$group",
            {"_id": {"rating": "$rating"}, "tally": {"$weird": "$rating"}},
        ),
        stage("$project", {"_id": 0, "rating": "$_id.rating", "tally": 1}),
    ],
    "group: an accumulator with two operators": [
        stage(
            "$group",
            {
                "_id": {"rating": "$rating"},
                "tally": {"$sum": "$rating", "$max": "$rating"},
            },
        ),
        stage("$project", {"_id": 0, "rating": "$_id.rating", "tally": 1}),
    ],
    # $lookup
    "join: a lookup with a pipeline and no fields": [
        stage("$lookup", {"from": "archive", "pipeline": [], "as": "joined"}),
        stage("$unwind", "$joined"),
    ],
}


def test_a_lookup_that_is_not_an_object_is_refused_when_the_query_is_read():
    # a join in a form that is not known is refused (it is a collection
    # nobody checked), it is not written raw
    with pytest.raises(MalformedQueryError):
        parse_query(
            {
                "collection": "things",
                "pipeline": [stage("$lookup", 5), stage("$unwind", "$joined")],
            }
        )


@pytest.mark.parametrize("name", sorted(NEAR_MISSES))
def test_a_shape_that_is_not_exact_is_written_raw(name):
    stages = NEAR_MISSES[name]
    query = parse_query({"collection": "things", "pipeline": stages})
    text = to_python(query)
    assert "raw_stage" in text, text


def test_a_lookup_without_an_unwind_is_the_lookup_step_not_a_join():
    # a lookup alone (or followed by another step) is the `lookup` step
    lookup = stage(
        "$lookup",
        {
            "from": "archive",
            "localField": "rating",
            "foreignField": "stock",
            "as": "joined",
        },
    )
    for stages, tail in (
        ([lookup], ""),
        ([lookup, stage("$limit", 1)], ".limit(1)"),
    ):
        text = to_python(
            parse_query({"collection": "things", "pipeline": stages})
        )
        assert "raw_stage" not in text, text
        assert ".join(" not in text
        assert text.endswith(tail)


def test_a_single_count_stage_is_written_raw():
    query = parse_query(
        {"collection": "things", "pipeline": [{"$count": "tally"}]}
    )
    assert to_python(query) == 'frame("things").raw_stage({"$count": "tally"})'


def test_a_group_key_with_another_name_is_a_keyword():
    stages = (
        NamedBuilder("things")
        .group_by(region="address.country")
        .agg(tally=agg.Count())
        .get_aggregation_pipeline()
    )
    query = parse_query({"collection": "things", "pipeline": stages})
    assert (
        'group_by(region="address.country").agg(tally=Count())'
        in to_python(query)
    )


def test_a_window_without_a_sort_says_only_what_it_has():
    stages = (
        NamedBuilder("things")
        .with_columns(rating=agg.Sum("score").over(partition_by="branch"))
        .get_aggregation_pipeline()
    )
    query = parse_query({"collection": "things", "pipeline": stages})
    assert to_python(query) == (
        'frame("things").with_columns(rating=Sum("score").over(partition_by="branch"))'
    )


def test_a_stage_with_two_keys_is_written_raw():
    stages = [{"$match": {"rating": 1}, "$limit": 2}]
    text = to_python(Query(collection="things", pipeline=stages))
    assert text == (
        'frame("things").raw_stage({"$match": {"rating": 1}, "$limit": 2})'
    )


def test_an_empty_pipeline_is_the_bare_frame():
    query = parse_query({"collection": "things", "pipeline": []})
    assert to_python(query) == 'frame("things")'
