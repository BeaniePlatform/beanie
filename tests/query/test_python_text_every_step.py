"""For every step the code reader accepts (`STEPS`) one sample call is built,
written as Frame code by `to_python` and read back by `read_code`
(docs/batteries/mcp.md "What the client gets", the `code` argument and the
`python` of the answer).

The table pins the answer for each step: the code of a step either reads back
to the same stages, or has a stage no recogniser writes as a step and so is
shown with `raw_stage`, which `read_code` refuses. A step that moves from one
set to the other changes what the MCP answer shows, so the sets below are
changed in the same commit as the code that moves it."""

import pytest

from beanie import agg
from beanie.platform.explore import _steps
from beanie.platform.explore._code import NamedBuilder, read_code
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit

SAMPLES = {
    "filter": lambda: NamedBuilder("orders").filter({"plan": "pro"}),
    "select": lambda: NamedBuilder("orders").select("rating", "stock.brand"),
    "with_columns": lambda: NamedBuilder("orders").with_columns(score=1),
    "group_by": lambda: (
        NamedBuilder("orders").group_by("plan").agg(tally=agg.Count())
    ),
    "sort": lambda: NamedBuilder("orders").sort("-amount"),
    "limit": lambda: NamedBuilder("orders").limit(5),
    "skip": lambda: NamedBuilder("orders").skip(3),
    "count": lambda: NamedBuilder("orders").count("tally"),
    "sample": lambda: NamedBuilder("orders").sample(3),
    "top": lambda: NamedBuilder("orders").top("amount", n=3, as_="tally"),
    "time_bucket": lambda: (
        NamedBuilder("orders")
        .time_bucket("created", "day")
        .agg(tally=agg.Count())
    ),
    "bucket": lambda: (
        NamedBuilder("orders")
        .bucket("amount", boundaries=[0, 10, 100])
        .agg(tally=agg.Count())
    ),
    "pivot": lambda: NamedBuilder("orders").pivot(
        index="rating", on="stock", value=agg.Sum("brand")
    ),
    "facet": lambda: NamedBuilder("orders").facet(
        rating=lambda frame: frame.limit(1)
    ),
    "explode": lambda: NamedBuilder("orders").explode("items"),
    "drop": lambda: NamedBuilder("orders").drop("rating"),
    "lookup": lambda: NamedBuilder("orders").lookup(
        "customers", left_on="brand", as_="cust"
    ),
    "join": lambda: NamedBuilder("orders").join(
        "customers", left_on="brand", right_on="_id", as_="cust"
    ),
    "concat": lambda: NamedBuilder("orders").concat("archived"),
    "union": lambda: NamedBuilder("orders").union("archived"),
    "rename": lambda: NamedBuilder("orders").rename(rating="stock"),
    "unique": lambda: NamedBuilder("orders").unique("rating"),
    "drop_nulls": lambda: NamedBuilder("orders").drop_nulls("rating"),
    "fill_null": lambda: NamedBuilder("orders").fill_null(rating=0),
    "unpivot": lambda: NamedBuilder("orders").unpivot(on=["rating", "stock"]),
    "describe": lambda: NamedBuilder("orders").describe("rating"),
    "forward_fill": lambda: NamedBuilder("orders").forward_fill(
        "rating", sort="updated"
    ),
    "backward_fill": lambda: NamedBuilder("orders").backward_fill(
        "rating", sort="updated"
    ),
    "densify": lambda: NamedBuilder("orders").densify("updated", step=1),
}

# `distinct` is not a stage of its own: the reader turns it into the stages of
# unique (a group and a replace), so it has no sample of its own here
NOT_A_STAGE = {"distinct"}

# the steps whose code reads back to the same stages today
SHOWN_AS_STEPS = {
    "filter",
    "select",
    "group_by",
    "sort",
    "limit",
    "skip",
    "count",
    "sample",
    "top",
    "explode",
    "join",
    "concat",
    "union",
    "drop_nulls",
    "forward_fill",
    "backward_fill",
    "densify",
    "with_columns",
    "drop",
    "lookup",
    "rename",
    "unique",
    "fill_null",
    "time_bucket",
    "bucket",
    "pivot",
    "unpivot",
    "describe",
}

# the steps whose code reads back to the same stages but is written with the
# name of another step (the stages are the same), so "reads back" here means
# the same stages, not the same step name
WRITTEN_AS = {
    "backward_fill": "forward_fill",
    "concat": "union",
    "drop_nulls": "filter",
    "top": "group_by",
}

# the steps with a stage that no recogniser writes as a step: their code has
# `raw_stage` and `read_code` refuses it. Only `facet` is left: its branches
# are functions, which the code reader does not accept.
SHOWN_AS_RAW = {
    "facet",
}


def code_of(name):
    stages = SAMPLES[name]().get_aggregation_pipeline()
    return stages, to_python(
        parse_query({"collection": "orders", "pipeline": stages})
    )


def test_every_step_of_the_code_language_has_a_sample():
    assert sorted(_steps.STEPS - NOT_A_STAGE - set(SAMPLES)) == []
    assert sorted(set(SAMPLES) - _steps.STEPS) == []


def test_every_sample_is_in_exactly_one_set():
    assert set() == SHOWN_AS_STEPS & SHOWN_AS_RAW
    assert set(SAMPLES) == SHOWN_AS_STEPS | SHOWN_AS_RAW


@pytest.mark.parametrize("name", sorted(SHOWN_AS_STEPS))
def test_the_code_of_a_step_reads_back_to_the_same_stages(name):
    stages, code = code_of(name)
    assert "raw_stage" not in code
    assert f".{WRITTEN_AS.get(name, name)}(" in code
    assert read_code(code).pipeline == stages


@pytest.mark.parametrize("name", sorted(SHOWN_AS_RAW))
def test_a_step_without_a_recogniser_is_shown_with_raw_stage(name):
    _, code = code_of(name)
    assert "raw_stage" in code
    with pytest.raises(Exception, match="raw_stage"):
        read_code(code)


def test_distinct_reads_as_the_stages_of_unique():
    stages = read_code('frame("orders").distinct("rating")').pipeline
    assert stages == SAMPLES["unique"]().get_aggregation_pipeline()
