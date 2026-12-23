"""The text of a stage is used only when the step makes EXACTLY that stage,
and a column named `self` never crashes the printer (docs/batteries/admin-data.md
"Code instead of a pipeline").

- `$sum: true` counts nothing in MongoDB; `Count()` makes `$sum: 1`. A
  `True` is not a `1`, a `-0.0` is not a `0`, and the order of the keys of a
  `$project` is the order of its fields.
- a column named `self` is not a keyword of the text (the step is a method,
  `self=` is a second `self`): the stage is written raw.
- infinite numbers have no text the reader accepts: the stage stays raw."""

import pytest

from beanie import agg
from beanie.platform.explore._code import NamedBuilder, read_code
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit


def code_of(stages):
    return to_python(parse_query({"collection": "orders", "pipeline": stages}))


BUCKET_PROJECT = {"$project": {"_id": 0, "bucket": "$_id", "tally": "$tally"}}


def bucket(output, **spec):
    return [
        {
            "$bucket": {
                "groupBy": "$score",
                "boundaries": [0, 5],
                "output": output,
                **spec,
            }
        },
        BUCKET_PROJECT,
    ]


def time_bucket(output):
    return [
        {
            "$group": {
                "_id": {
                    "bucket": {
                        "$dateTrunc": {
                            "date": "$created",
                            "unit": "day",
                            "timezone": "UTC",
                        }
                    }
                },
                **output,
            }
        },
        {"$project": {"_id": 0, "bucket": "$_id.bucket", "tally": "$tally"}},
        {"$sort": {"bucket": 1}},
    ]


def pivot(output):
    stages = (
        NamedBuilder("orders")
        .pivot(index="rating", on="stock")
        .get_aggregation_pipeline()
    )
    stages[0]["$group"] = {**stages[0]["$group"], **output}
    return stages


SELF_NAMED = [
    [{"$set": {"self": 5}}],
    [{"$set": {"self": {"$ifNull": ["$self", 0]}}}],
    bucket({"self": {"$sum": 1}}),
    time_bucket({"self": {"$sum": 1}}),
    pivot({"self": {"$sum": 1}}),
    [
        {"$group": {"_id": {"rating": "$rating"}, "self": {"$sum": 1}}},
        {"$project": {"_id": 0, "rating": "$_id.rating", "self": "$self"}},
    ],
]


@pytest.mark.parametrize("stages", SELF_NAMED)
def test_a_column_named_self_is_written_raw_not_a_crash(stages):
    assert "raw_stage" in code_of(stages)


def test_a_column_read_as_a_value_named_self_is_text_that_reads_back():
    """`self` as a value is `Col("self")`, not a keyword."""
    stages = [{"$set": {"stock": "$self"}}, {"$unset": ["self"]}]
    text = code_of(stages)
    assert "raw_stage" not in text
    assert read_code(text).pipeline == stages


BOOL_OR_FLOAT = [
    bucket({"tally": {"$sum": True}}),
    time_bucket({"tally": {"$sum": True}}),
    pivot({"value": {"$sum": True}}),
    bucket({"tally": {"$sum": 1.0}}),
    time_bucket({"tally": {"$sum": 1.0}}),
    [
        {"$limit": 1},
        {"$project": {"_id": False, "rating": 1}},
    ],
]


@pytest.mark.parametrize("stages", BOOL_OR_FLOAT)
def test_a_true_or_a_float_is_not_the_integer_the_step_makes(stages):
    code = code_of(stages)
    assert "Count()" not in code
    assert "raw_stage" in code


def test_the_same_stages_with_a_one_are_still_a_step():
    code = code_of(bucket({"tally": {"$sum": 1}}))
    assert "raw_stage" not in code
    assert "Count()" in code


def test_an_unpivot_whose_project_changes_the_order_stays_raw():
    stages = (
        NamedBuilder("orders")
        .unpivot(on=["rating"], index=["branch", "joined"])
        .get_aggregation_pipeline()
    )
    project = stages[2]["$project"]
    stages[2]["$project"] = {
        "joined": project["joined"],
        "branch": project["branch"],
        **{
            key: value
            for key, value in project.items()
            if key not in ("joined", "branch")
        },
    }
    assert "raw_stage" in code_of(stages)


def test_a_bucket_with_an_infinite_boundary_stays_raw():
    stages = bucket({"tally": {"$sum": 1}})
    stages[0]["$bucket"]["boundaries"] = [0, float("inf")]
    assert "raw_stage" in code_of(stages)
    stages[0]["$bucket"]["boundaries"] = [0, 5]
    stages[0]["$bucket"]["default"] = float("nan")
    assert "raw_stage" in code_of(stages)


def test_a_real_step_still_reads_as_a_step_with_the_agg_import():
    # guard against the strict compare refusing what the steps make
    stages = (
        NamedBuilder("orders")
        .time_bucket("created", "day")
        .agg(tally=agg.Count())
        .get_aggregation_pipeline()
    )
    assert "raw_stage" not in code_of(stages)
