"""A column name from a pipeline goes into the Python text as a keyword only
when it is a plain keyword name (docs/batteries/admin-data.md "Code instead of
a pipeline"). Any other name (a space, a Python word, a name that carries
code, a new line, a leading underscore) gives no recognised step, so the stage
is written with `raw_stage`, where the name goes through a text literal. The
text always parses, and a text without `raw_stage` reads back as the same
pipeline."""

import ast

import pytest

from beanie import agg
from beanie.platform.explore._code import NamedBuilder, read_code
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit

BAD_NAMES = [
    "my total",
    "class",
    "total=Count()).limit(1).with_columns(extra",
    "total\nimport os",
    "1st",
    "_hidden",
    "café",
    "",
]
GOOD_NAMES = ["total", "total2", "Total_Sum"]


def query_of(pipeline):
    return parse_query({"collection": "orders", "pipeline": pipeline})


def group(name):
    return (
        NamedBuilder("orders")
        .group_by("customer")
        .agg(**{name: agg.Sum("amount")})
        .get_aggregation_pipeline()
    )


def group_key(name):
    return (
        NamedBuilder("orders")
        .group_by(**{name: "customer"})
        .agg(count=agg.Count())
        .get_aggregation_pipeline()
    )


def moving(name):
    return (
        NamedBuilder("orders")
        .with_columns(
            **{name: agg.ExpMovingAvg("amount", alpha=0.5).over(sort="placed")}
        )
        .get_aggregation_pipeline()
    )


def windowed(name):
    return (
        NamedBuilder("orders")
        .with_columns(**{name: agg.Sum("amount").over(sort="placed")})
        .get_aggregation_pipeline()
    )


BUILDERS = [group, group_key, moving, windowed]


def check(pipeline):
    query = query_of(pipeline)
    text = to_python(query)
    ast.parse(text)
    if ".raw_stage(" not in text:
        assert read_code(text).pipeline == query.pipeline
    return text


@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize("name", BAD_NAMES)
def test_a_name_that_is_not_a_plain_keyword_is_written_with_raw_stage(
    build, name
):
    text = check(build(name))
    assert ".raw_stage(" in text


@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize("name", GOOD_NAMES)
def test_a_plain_name_is_still_written_as_a_step(build, name):
    text = check(build(name))
    assert ".raw_stage(" not in text
    assert name in text
