"""The Frame code that stands for a pipeline, as text (docs/batteries/mcp.md
"What the client gets": the answer of a query shows the Frame code under
`python`; docs/batteries/admin-data.md "Code instead of a pipeline").

A client that wrote a pipeline gets the same question as Beanie code, so it
can be copied into a program. The code is only shown, never run. What the
text can say with the steps of Frame it says with them; a stage that has no
step is written with `raw_stage`, so the text always means the same pipeline.
The text of the recognised shapes is read back by the code reader and must
give the pipeline it came from."""

import pytest

from beanie import agg
from beanie.platform.explore._code import NamedBuilder, read_code
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit


def orders() -> NamedBuilder:
    return NamedBuilder("orders")


def one_line(text):
    """The text of a long chain is wrapped, one step to a line, inside
    brackets; this gives it back as the one line it stands for."""
    if text.startswith("(\n"):
        return "".join(line.strip() for line in text.split("\n")[1:-1])
    return text


def text_of(builder, collection="orders"):
    query = parse_query(
        {
            "collection": collection,
            "pipeline": builder.get_aggregation_pipeline(),
        }
    )
    return to_python(query)


CHAINS = [
    lambda: orders().filter({"plan": "pro"}),
    lambda: orders().filter({"plan": "pro"}).sort("-amount").limit(5),
    lambda: orders().skip(10).limit(5),
    lambda: orders().count("total"),
    lambda: orders().sample(3),
    lambda: orders().select("status", "customer.country"),
    lambda: orders().explode("items"),
    lambda: orders().union("archived_orders"),
    lambda: (
        orders()
        .union("archived_orders")
        .group_by("status")
        .agg(count=agg.Count())
    ),
    lambda: (
        orders()
        .group_by("plan")
        .agg(
            count=agg.Count(),
            total=agg.Sum("amount"),
            best=agg.Max("amount"),
        )
    ),
    lambda: (
        orders()
        .group_by("plan", country="customer.country")
        .agg(average=agg.Avg("amount"), first=agg.First("amount"))
    ),
    lambda: orders().group_by("plan").agg(),
    lambda: orders().join(
        "customers", left_on="customer_id", right_on="_id", as_="customer"
    ),
    lambda: orders().join("customers", left_on="customer_id", how="left"),
    lambda: (
        orders()
        .filter({"status": "paid"})
        .join("customers", left_on="customer_id", as_="customer")
        .group_by(country="customer.country")
        .agg(revenue=agg.Sum("total"))
        .sort("-revenue")
        .limit(3)
    ),
    lambda: orders().skip(1).count("total").select("total"),
    lambda: orders().with_columns(
        running=agg.Sum("total").over(sort="placed")
    ),
    lambda: orders().with_columns(
        running=agg.Sum("total").over(sort="-placed", window="running")
    ),
    lambda: orders().with_columns(
        running=agg.Avg("total").over(
            partition_by="country", sort="placed", window=(-2, 0)
        )
    ),
    lambda: orders().with_columns(
        running=agg.Sum("total").over(
            sort="placed", window=agg.Range(-7, 0, unit="day")
        )
    ),
    lambda: orders().with_columns(
        running=agg.Max("total").over(
            sort="total", window=agg.Range("unbounded", "current")
        )
    ),
]


@pytest.mark.parametrize("chain", CHAINS)
def test_the_text_of_a_chain_reads_back_to_the_same_pipeline(chain):
    builder = chain()
    text = text_of(builder)
    again = read_code(text)
    assert again.collection == "orders"
    assert again.pipeline == builder.get_aggregation_pipeline()


def test_the_text_starts_with_the_collection():
    text = text_of(orders().limit(1), collection="tickets")
    assert text == 'frame("tickets").limit(1)'


def test_a_match_is_a_filter_with_the_same_object():
    text = text_of(orders().filter({"amount": {"$gt": 1}}))
    assert text == 'frame("orders").filter({"amount": {"$gt": 1}})'


def test_a_group_is_written_with_its_accumulators():
    text = text_of(
        orders()
        .group_by("plan")
        .agg(count=agg.Count(), total=agg.Sum("amount"))
    )
    assert text == (
        'frame("orders").group_by("plan")'
        '.agg(count=Count(), total=Sum("amount"))'
    )


def test_a_stage_without_a_step_is_written_with_raw_stage():
    query = parse_query(
        {
            "collection": "orders",
            "pipeline": [
                {"$match": {"status": "paid"}},
                {"$addFields": {"weekday": {"$dayOfWeek": "$placed"}}},
                {"$limit": 2},
            ],
        }
    )
    assert one_line(to_python(query)) == (
        'frame("orders").filter({"status": "paid"})'
        '.raw_stage({"$addFields": {"weekday": {"$dayOfWeek": "$placed"}}})'
        ".limit(2)"
    )


def test_a_group_that_is_not_the_frame_shape_is_raw():
    query = parse_query(
        {
            "collection": "orders",
            "pipeline": [{"$group": {"_id": "$plan", "count": {"$sum": 1}}}],
        }
    )
    assert to_python(query) == (
        'frame("orders").raw_stage({"$group": {"_id": "$plan", '
        '"count": {"$sum": 1}}})'
    )


def test_an_empty_pipeline_is_the_collection_itself():
    assert (
        to_python(parse_query({"collection": "orders"})) == 'frame("orders")'
    )


def test_a_long_text_is_one_line_per_step():
    chain = (
        orders()
        .filter({"status": "paid"})
        .join("customers", left_on="customer_id", as_="customer")
        .group_by(country="customer.country")
        .agg(revenue=agg.Sum("total"), orders=agg.Count())
        .sort("-revenue")
        .limit(3)
    )
    text = text_of(chain)
    assert text.startswith("(\n    frame(")
    assert text.endswith("\n)")
    assert read_code(text).pipeline == chain.get_aggregation_pipeline()


def test_a_count_is_written_as_one_step_not_four_raw_stages():
    text = text_of(orders().filter({"status": "paid"}).count("total"))
    assert text == 'frame("orders").filter({"status": "paid"}).count("total")'


def test_a_count_after_other_steps_is_still_one_step():
    builder = orders().skip(2).count("total").select("total")
    text = text_of(builder)
    assert text == 'frame("orders").skip(2).count("total").select("total")'
    assert read_code(text).pipeline == builder.get_aggregation_pipeline()


def test_a_group_that_only_looks_like_a_count_stays_raw():
    stages = [
        {"$group": {"_id": None, "total": {"$sum": 1}}},
        {"$project": {"_id": 0}},
    ]
    query = parse_query({"collection": "orders", "pipeline": stages})
    assert one_line(to_python(query)) == (
        'frame("orders").raw_stage({"$group": {"_id": None, '
        '"total": {"$sum": 1}}}).raw_stage({"$project": {"_id": 0}})'
    )


def test_a_window_is_written_as_a_column_over_a_window():
    builder = orders().with_columns(
        running=agg.Sum("total").over(
            sort="placed", window=agg.Range(-7, 0, unit="day")
        )
    )
    assert one_line(text_of(builder)) == (
        'frame("orders").with_columns(running=Sum("total").over('
        'sort="placed", window=Range(-7, 0, unit="day")))'
    )


def test_a_window_with_several_columns_stays_raw():
    stage = {
        "$setWindowFields": {
            "sortBy": {"placed": 1},
            "output": {
                "running": {
                    "$sum": "$total",
                    "window": {"documents": [-1, 0]},
                },
                "whole": {"$sum": "$total"},
            },
        }
    }
    query = parse_query({"collection": "orders", "pipeline": [stage]})
    assert one_line(to_python(query)).startswith(
        'frame("orders").raw_stage({"$setWindowFields"'
    )


def written_and_read_back(build):
    builder = build(NamedBuilder("readings"))
    pipeline = builder.get_aggregation_pipeline()
    text = to_python(
        parse_query({"collection": "readings", "pipeline": pipeline})
    )
    assert "raw_stage" not in text, text
    return text, read_code(text).pipeline == pipeline


@pytest.mark.parametrize(
    "build",
    [
        lambda b: b.forward_fill("price", sort="day"),
        lambda b: b.forward_fill(
            "price", "volume", sort="-day", partition_by="ticker"
        ),
        lambda b: b.backward_fill(
            "price", sort="day", partition_by=["ticker", "market"]
        ),
        lambda b: b.densify("day", step=1),
        lambda b: b.densify("day", step=2, unit="day", partition_by="ticker"),
        lambda b: b.densify("day", step=1, bounds=[0, 10]),
        lambda b: b.with_columns(
            smooth=agg.ExpMovingAvg("price", alpha=0.5).over(sort="day")
        ),
        lambda b: b.with_columns(
            smooth=agg.ExpMovingAvg("price", n=10).over(
                sort="day", partition_by="ticker"
            )
        ),
    ],
    ids=[
        "forward_fill",
        "forward_fill_two_columns_descending_partition",
        "backward_fill_two_partition_fields",
        "densify_step",
        "densify_unit_partition",
        "densify_bounds",
        "moving_average_alpha",
        "moving_average_periods",
    ],
)
def test_fill_densify_and_moving_average_are_written_as_frame_code(build):
    text, same = written_and_read_back(build)
    assert same, text


def test_the_row_limit_of_a_query_is_part_of_its_text():
    query = parse_query(
        {
            "collection": "orders",
            "pipeline": [{"$match": {"plan": "pro"}}],
            "limit": 5,
        }
    )
    text = to_python(query)
    assert text == 'frame("orders").filter({"plan": "pro"}).limit(5)'
    assert read_code(text).pipeline == query.pipeline + [{"$limit": 5}]


def test_a_query_without_a_row_limit_gets_no_limit_step():
    query = parse_query({"collection": "orders", "pipeline": []})
    assert to_python(query) == 'frame("orders")'
