"""The printer of expressions never raises on a crooked stage and never
prints text that reads back as another stage. For every stage here the text
either has `raw_stage` or `read_code` gives the same stages back
(docs/batteries/admin-data.md "Code instead of a pipeline")."""

import pytest

from beanie.platform.explore._code import read_code
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit


def holds(stages):
    text = to_python(
        parse_query({"collection": "archive", "pipeline": stages})
    )
    if "raw_stage" in text:
        return text
    assert read_code(text).pipeline == stages, text
    return text


def group(spec, project=None):
    return [
        {"$group": {"_id": None, "score": spec}},
        {"$project": project or {"_id": 0, "score": "$score"}},
    ]


def percentile(p):
    return {
        "$percentile": {"input": "$rating", "p": p, "method": "approximate"}
    }


@pytest.mark.parametrize(
    "p",
    [True, "0.5", [[0.5]], [float("inf")], [float("nan")], 0.5, None, {}],
)
def test_a_crooked_quantile_stays_raw(p):
    assert "raw_stage" in holds(group(percentile(p)))


@pytest.mark.parametrize(
    "spec",
    [
        {"$median": {"input": "$rating"}},
        {"$median": {"input": "$rating", "method": "exact"}},
        {"$median": {"input": "$rating", "method": "approximate", "extra": 1}},
        {"$median": {"input": "rating", "method": "approximate"}},
        {"$sum": {"$add": [float("inf"), "$rating"]}},
        {"$sum": {"$add": [float("nan"), "$rating"]}},
    ],
)
def test_a_crooked_accumulator_stays_raw(spec):
    assert "raw_stage" in holds(group(spec))


def test_an_expression_key_next_to_a_plain_key_reads_back():
    stages = [
        {
            "$group": {
                "_id": {"rating": "$rating", "updated": {"$type": "$stock"}},
                "tally": {"$sum": 1},
            }
        },
        {
            "$project": {
                "_id": 0,
                "rating": "$_id.rating",
                "updated": "$_id.updated",
                "tally": "$tally",
            }
        },
    ]
    assert "raw_stage" not in holds(stages)


def nested(depth):
    value = "$rating"
    for _ in range(depth):
        value = {"$abs": value}
    return [{"$set": {"score": value}}]


def test_the_depth_limit_of_an_expression_is_a_boundary():
    assert "raw_stage" not in holds(nested(11))
    assert "raw_stage" in holds(nested(40))


def test_a_comparison_with_three_arguments_is_not_is_null():
    text = holds([{"$set": {"score": {"$lte": ["$rating", None, 1]}}}])
    assert "IsNull" not in text


@pytest.mark.parametrize(
    "stages",
    [
        [{"$set": {"score": {"$add": ["\ud800", "$rating"]}}}],
        [{"$match": {"rating": "\ud800"}}],
        [{"$set": {"score": "\udfff"}}],
        [
            {"$sort": {"rating": 1}},
            {"$set": {"score": {"$concat": ["a\ud800b", "$brand"]}}},
        ],
    ],
)
def test_a_string_with_no_utf8_form_is_written_escaped_and_reads_back(stages):
    """A lone surrogate is written as the escape `\\ud800`: the text is
    plain ASCII for it, so it can be encoded, shown and read back."""
    text = to_python(
        parse_query({"collection": "archive", "pipeline": stages})
    )
    text.encode("utf-8")
    assert read_code(text).pipeline == stages, text
