"""time_bucket, bucket, pivot, unpivot and describe are written as steps, not
with `raw_stage`, and the code reads back to the stages it came from. Each
text is built again by the real step and compared, so a stage that only looks
like one of them stays raw. `facet` stays raw: its branches are functions,
which the code reader does not accept (docs/batteries/admin-data.md "Code
instead of a pipeline")."""

import pytest

from beanie import agg
from beanie.platform.explore._code import NamedBuilder, read_code
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit


def code_of(stages):
    return to_python(parse_query({"collection": "orders", "pipeline": stages}))


CASES = [
    (
        lambda: (
            NamedBuilder("orders")
            .time_bucket("created", "day")
            .agg(tally=agg.Count())
        ),
        '.time_bucket("created", "day"',
    ),
    (
        lambda: (
            NamedBuilder("orders")
            .time_bucket("created", "month", as_="period")
            .agg()
        ),
        'as_="period"',
    ),
    (
        lambda: (
            NamedBuilder("orders")
            .time_bucket(
                "created",
                "month",
                every=2,
                as_="period",
                timezone="Europe/Rome",
                by="plan",
            )
            .agg(tally=agg.Count(), total=agg.Sum("amount"))
        ),
        "every=2",
    ),
    (
        lambda: (
            NamedBuilder("orders").time_bucket("created", "day").agg().limit(3)
        ),
        ".limit(3)",
    ),
    (
        lambda: (
            NamedBuilder("orders")
            .bucket("amount", boundaries=[0, 10, 100])
            .agg(tally=agg.Count())
        ),
        "boundaries=[0, 10, 100]",
    ),
    (
        lambda: (
            NamedBuilder("orders")
            .bucket("amount", boundaries=[0, 10], default="score")
            .agg(tally=agg.Sum("quantity"))
        ),
        'default="score"',
    ),
    (
        lambda: NamedBuilder("orders").bucket("amount", auto=10).agg(),
        "auto=10",
    ),
    (
        lambda: NamedBuilder("orders").pivot(
            index="rating", on="stock", value=agg.Sum("brand")
        ),
        '.pivot(index="rating", on="stock", value=Sum("brand"))',
    ),
    (
        lambda: NamedBuilder("orders").pivot(index="rating", on="stock"),
        '.pivot(index="rating", on="stock"',
    ),
    (
        lambda: NamedBuilder("orders").unpivot(on=["rating", "stock"]),
        '.unpivot(on=["rating", "stock"]',
    ),
    (
        lambda: NamedBuilder("orders").unpivot(
            on=["rating", "stock"],
            index=["id"],
            variable_name="variant",
            value_name="weight",
        ),
        'index=["id"]',
    ),
    (lambda: NamedBuilder("orders").describe("rating"), '.describe("rating")'),
    (
        lambda: NamedBuilder("orders").describe("rating", "stock"),
        '.describe("rating", "stock")',
    ),
    (
        lambda: NamedBuilder("orders").describe("rating", median=True),
        "median=True",
    ),
]


@pytest.mark.parametrize("make,expected", CASES)
def test_the_step_is_written_as_a_step_and_reads_back(make, expected):
    stages = make().get_aggregation_pipeline()
    code = code_of(stages)
    assert "raw_stage" not in code
    assert expected in code
    assert read_code(code).pipeline == stages


def test_a_time_bucket_with_a_changed_sort_stays_raw():
    stages = (
        NamedBuilder("orders")
        .time_bucket("created", "day")
        .agg()
        .get_aggregation_pipeline()
    )
    stages[-1] = {"$sort": {"bucket": -1}}
    assert "raw_stage" in code_of(stages)


def test_a_bucket_with_another_output_stays_raw():
    stages = (
        NamedBuilder("orders")
        .bucket("amount", auto=3)
        .agg()
        .get_aggregation_pipeline()
    )
    stages[0]["$bucketAuto"]["output"] = {"count": {"$sum": 2}}
    assert "raw_stage" in code_of(stages)


def test_an_unpivot_with_a_field_that_is_not_a_reference_stays_raw():
    stages = (
        NamedBuilder("orders")
        .unpivot(on=["rating", "stock"])
        .get_aggregation_pipeline()
    )
    stages[0]["$set"]["_unpivot"][0]["value"] = 5
    assert "raw_stage" in code_of(stages)


def test_a_describe_with_another_column_name_stays_raw():
    stages = (
        NamedBuilder("orders").describe("rating").get_aggregation_pipeline()
    )
    stages[1]["$project"]["rows"][0]["column"] = "other"
    assert "raw_stage" in code_of(stages)


def test_a_facet_stays_raw_and_the_reader_refuses_it():
    stages = (
        NamedBuilder("orders")
        .facet(rating=lambda f: f.limit(1))
        .get_aggregation_pipeline()
    )
    code = code_of(stages)
    assert "raw_stage" in code
    with pytest.raises(Exception, match="raw_stage"):
        read_code(code)
