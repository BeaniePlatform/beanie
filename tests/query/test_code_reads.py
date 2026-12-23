"""The code reader reads a collection by name: what it accepts without any
model class, and that it gives the pipeline of the real call (docs/batteries/
admin-data.md "Code instead of a pipeline"; docs/batteries/mcp.md "What the
client gets": the `code` of the `query` tool). The reader never runs the code
it is given: it parses the text, walks the tree and lets only a short list of
names, calls and operators through. What it refuses is in
test_code_refusals.py, the limits are in test_code_limits.py, the code that
names a model class is in test_code_reads_models.py."""

import pytest

from beanie import agg
from beanie.exceptions import QueryError
from beanie.platform.explore._code import NamedBuilder, read_code

pytestmark = pytest.mark.unit


def test_a_collection_is_named_by_text():
    query = read_code(
        'frame("orders").filter({"plan": "pro"}).group_by("country")'
        ".agg(orders=Count())"
    )
    assert query.collection == "orders"
    assert query.pipeline[0] == {"$match": {"plan": "pro"}}
    assert query.pipeline[1]["$group"]["_id"] == {"country": "$country"}
    assert query.reads == ("orders",)


def test_agg_names_work_with_and_without_the_prefix():
    plain = read_code(
        'frame("orders").group_by("country").agg(total=Sum("amount"))'
    )
    prefixed = read_code(
        'frame("orders").group_by("country").agg(total=agg.Sum("amount"))'
    )
    assert plain.pipeline == prefixed.pipeline


def test_a_join_by_name_lists_both_collections_as_read():
    query = read_code(
        'frame("orders").join("customers", left_on="customer_id", '
        'right_on="_id")'
    )
    assert query.reads == ("orders", "customers")


def test_fields_may_be_written_with_col():
    query = read_code('frame("orders").filter(col("amount") > 10)')
    assert query.pipeline == [{"$match": {"amount": {"$gt": 10}}}]
    nested = read_code(
        'frame("orders").group_by(col("customer.country")).agg(orders=Count())'
    )
    assert nested.pipeline[0]["$group"]["_id"] == {
        "country": "$customer.country"
    }


def test_a_facet_branch_is_a_lambda_over_the_branch():
    query = read_code(
        'frame("orders").facet(total=lambda branch: branch.count("orders"), '
        'top=lambda branch: branch.sort("-amount").limit(1))'
    )
    assert query.pipeline == [
        {
            "$facet": {
                "total": [{"$count": "orders"}],
                "top": [{"$sort": {"amount": -1}}, {"$limit": 1}],
            }
        }
    ]


def test_a_collection_may_be_given_instead_of_named_in_the_code():
    query = read_code('frame().filter({"plan": "pro"})', collection="orders")
    assert query.collection == "orders"
    assert query.pipeline == [{"$match": {"plan": "pro"}}]


def test_multi_line_code_in_brackets_is_read():
    query = read_code(
        """(
        frame("orders")
        .filter({"plan": "pro"})
        .limit(5)
    )"""
    )
    assert query.pipeline == [{"$match": {"plan": "pro"}}, {"$limit": 5}]


def test_the_reader_does_not_change_between_calls():
    first = read_code('frame("orders").limit(1)')
    second = read_code('frame("orders").limit(2)')
    assert first.pipeline == [{"$limit": 1}]
    assert second.pipeline == [{"$limit": 2}]


@pytest.mark.parametrize(
    "text, value",
    [
        ("None", None),
        ("True", True),
        ("2.5", 2.5),
        ("(1, 2)", [1, 2]),
        (
            '{"city": ["Oslo", 1.5, None], "paid": True}',
            {"city": ["Oslo", 1.5, None], "paid": True},
        ),
    ],
    ids=["none", "bool", "float", "tuple", "nested"],
)
def test_plain_values_pass_through_the_pipeline_unchanged(text, value):
    query = read_code(f'frame("orders").filter({{"plan": {text}}})')
    assert query.pipeline == [{"$match": {"plan": value}}]


def test_a_negative_number_is_a_plain_number():
    query = read_code(
        'frame("orders").filter({"discount": -1.5}).with_columns('
        'running=Sum("total").over(sort="day", window=(-2, 0)))'
    )
    assert query.pipeline[0] == {"$match": {"discount": -1.5}}
    window = query.pipeline[1]["$setWindowFields"]["output"]["running"][
        "window"
    ]
    assert window == {"documents": [-2, 0]}


def test_a_range_window_with_a_unit_is_read():
    query = read_code(
        'frame("orders").with_columns(running=Sum("total").over('
        'sort="day", window=Range(-7, 0, unit="day")))'
    )
    window = query.pipeline[0]["$setWindowFields"]["output"]["running"][
        "window"
    ]
    assert window == {"range": [-7, 0], "unit": "day"}


def test_a_window_inside_arithmetic_is_lifted_into_a_temporary_column():
    query = read_code(
        'frame("orders").group_by("plan").agg(revenue=Sum("amount"))'
        '.with_columns(share=col("revenue") / Sum("revenue")'
        '.over(window="all"))'
    )
    kinds = [list(stage)[0] for stage in query.pipeline]
    assert kinds[-3:] == ["$setWindowFields", "$set", "$unset"]


def test_a_window_as_a_whole_column_is_not_lifted():
    query = read_code(
        'frame("orders").group_by("plan").agg(revenue=Sum("amount"))'
        '.with_columns(total=Sum("revenue").over(window="all"))'
    )
    kinds = [list(stage)[0] for stage in query.pipeline]
    assert "$setWindowFields" in kinds
    assert "$unset" not in kinds


AGG_CLASSES = [
    name
    for name in agg.__all__
    if isinstance(getattr(agg, name), type)
    and name not in ("Accumulator", "Expression", "WindowExpr")
]


@pytest.mark.parametrize("name", AGG_CLASSES)
def test_every_class_of_the_agg_namespace_is_a_name_of_the_code(name):
    # the name is known to the reader: only the bare name, never called, is
    # refused, and the refusal is not "not allowed"
    with pytest.raises(QueryError) as caught:
        read_code(f"agg.{name}")
    assert "is not allowed" not in caught.value.message


EXPRESSIONS = [
    (
        'frame("orders").with_columns(name=Upper(col("customer")))',
        lambda builder: builder.with_columns(
            name=agg.Upper(agg.Col("customer"))
        ),
    ),
    (
        'frame("orders").with_columns(year=agg.Year(col("placed")))',
        lambda builder: builder.with_columns(year=agg.Year(agg.Col("placed"))),
    ),
    (
        'frame("orders").with_columns(rounded=Round(col("amount"), 2))',
        lambda builder: builder.with_columns(
            rounded=agg.Round(agg.Col("amount"), 2)
        ),
    ),
    (
        'frame("orders").with_columns(known=Coalesce(col("amount"), 0))',
        lambda builder: builder.with_columns(
            known=agg.Coalesce(agg.Col("amount"), 0)
        ),
    ),
    (
        'frame("orders").with_columns(rest=agg.Mod(col("amount"), 7))',
        lambda builder: builder.with_columns(
            rest=agg.Mod(agg.Col("amount"), 7)
        ),
    ),
    (
        'frame("orders").with_columns(whole=Op("$toLong", col("amount")))',
        lambda builder: builder.with_columns(
            whole=agg.Op("$toLong", agg.Col("amount"))
        ),
    ),
    (
        'frame("orders").filter(agg.Length(col("customer")) > 3)',
        lambda builder: builder.filter(agg.Length(agg.Col("customer")) > 3),
    ),
]


@pytest.mark.parametrize(
    "source, build", EXPRESSIONS, ids=[case[0][:60] for case in EXPRESSIONS]
)
def test_expression_functions_give_the_pipeline_of_the_real_call(
    source, build
):
    query = read_code(source)
    real = build(NamedBuilder("orders"))
    assert query.pipeline == real.get_aggregation_pipeline()


STEPS = [
    (
        'frame("orders").union("archived_orders")',
        lambda builder: builder.union("archived_orders"),
    ),
    (
        'frame("orders").concat("archived_orders")',
        lambda builder: builder.concat("archived_orders"),
    ),
    (
        'frame("orders").union(frame("archived_orders")'
        '.filter({"plan": "pro"}))',
        lambda builder: builder.union(
            NamedBuilder("archived_orders").filter({"plan": "pro"})
        ),
    ),
    (
        'frame("orders").rename(old_name="new_name")',
        lambda builder: builder.rename(old_name="new_name"),
    ),
    (
        'frame("orders").select("plan", doubled=col("amount") * 2)',
        lambda builder: builder.select("plan", doubled=agg.Col("amount") * 2),
    ),
    (
        'frame("orders").unique("plan", "country", keep="last")',
        lambda builder: builder.unique("plan", "country", keep="last"),
    ),
    (
        'frame("orders").distinct("plan")',
        lambda builder: builder.distinct("plan"),
    ),
    (
        'frame("orders").drop_nulls("plan", "country")',
        lambda builder: builder.drop_nulls("plan", "country"),
    ),
    (
        'frame("orders").fill_null(plan=0, country="none")',
        lambda builder: builder.fill_null(plan=0, country="none"),
    ),
    (
        'frame("orders").unpivot(["plan", "country"], index=["id"], '
        'variable_name="column", value_name="value")',
        lambda builder: builder.unpivot(
            ["plan", "country"],
            index=["id"],
            variable_name="column",
            value_name="value",
        ),
    ),
    (
        'frame("orders").describe("plan", "country", median=False)',
        lambda builder: builder.describe("plan", "country", median=False),
    ),
    (
        'frame("orders").forward_fill("price", sort="day", '
        'partition_by="ticker")',
        lambda builder: builder.forward_fill(
            "price", sort="day", partition_by="ticker"
        ),
    ),
    (
        'frame("orders").backward_fill("price", "volume", sort="-day")',
        lambda builder: builder.backward_fill("price", "volume", sort="-day"),
    ),
    (
        'frame("orders").densify("day", step=1, unit="day", '
        'partition_by="ticker")',
        lambda builder: builder.densify(
            "day", step=1, unit="day", partition_by="ticker"
        ),
    ),
    (
        'frame("orders").with_columns(average=ExpMovingAvg("price", '
        'alpha=0.5).over(sort="day"))',
        lambda builder: builder.with_columns(
            average=agg.ExpMovingAvg("price", alpha=0.5).over(sort="day")
        ),
    ),
    (
        'frame("orders").with_columns(average=agg.ExpMovingAvg("price", '
        'n=10).over(sort="day", partition_by="ticker"))',
        lambda builder: builder.with_columns(
            average=agg.ExpMovingAvg("price", n=10).over(
                sort="day", partition_by="ticker"
            )
        ),
    ),
]


@pytest.mark.parametrize(
    "source, build", STEPS, ids=[case[0][:60] for case in STEPS]
)
def test_the_steps_of_the_frame_give_the_pipeline_of_the_real_call(
    source, build
):
    query = read_code(source)
    real = build(NamedBuilder("orders"))
    assert query.pipeline == real.get_aggregation_pipeline()
    assert query.collection == "orders"


def test_a_union_lists_the_other_collection_as_read():
    query = read_code('frame("orders").union("archived_orders")')
    assert query.reads == ("orders", "archived_orders")
    nested = read_code(
        'frame("orders").union(frame("archive").filter({"plan": "pro"}))'
    )
    assert nested.reads == ("orders", "archive")


def test_a_union_can_be_followed_by_a_group():
    query = read_code(
        'frame("orders").union("archived_orders")'
        '.group_by("status").agg(orders=Count())'
    )
    assert query.pipeline[0] == {"$unionWith": "archived_orders"}
    assert list(query.pipeline[1]) == ["$group"]


@pytest.mark.parametrize("step", ["join", "lookup"])
def test_a_frame_without_steps_is_the_other_side_by_its_collection(step):
    query = read_code(
        f'frame("orders").{step}(frame("customers"), '
        'left_on="customer_id", right_on="_id", as_="customer")'
    )
    assert query.pipeline[0]["$lookup"]["from"] == "customers"
