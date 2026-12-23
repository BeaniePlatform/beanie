"""docs/frame/analysis.md: the two code listings of the page and the claims of
its bullets, run on a small shop."""

import datetime
import math

import pytest
from pydantic import BaseModel

from beanie import Document, agg
from beanie.exceptions import OperatorValueError, QueryError, UnknownFieldError
from tests.support.database import init

pytestmark = pytest.mark.scenario


class BuyerPart(BaseModel):
    country: str
    tier: str


class OrderLinePart(BaseModel):
    sku: str
    qty: int


class Order(Document):
    plan: str
    paid: bool
    total: float
    placed: datetime.datetime
    customer: BuyerPart
    items: list[OrderLinePart]


class Labelled(Document):
    labels: dict[str, str]


class Item(Document):
    name: str


@pytest.fixture
async def database():
    async with init(Order, Item, Labelled) as database:
        yield database


@pytest.fixture
async def orders(database):
    for plan, paid, total, day, country, tier, lines in [
        ("basic", True, 10.0, 1, "NL", "gold", [("a", 2), ("b", 1)]),
        ("basic", True, 20.0, 2, "NL", "plain", [("a", 1)]),
        ("pro", False, 30.0, 3, "DE", "gold", [("c", 5), ("a", 1), ("b", 1)]),
        ("pro", True, 40.0, 40, "DE", "gold", [("b", 3)]),
    ]:
        await Order(
            plan=plan,
            paid=paid,
            total=total,
            placed=datetime.datetime(2026, 1, 1)
            + datetime.timedelta(days=day),
            customer=BuyerPart(country=country, tier=tier),
            items=[OrderLinePart(sku=sku, qty=qty) for sku, qty in lines],
        ).insert()


def orders_frame():
    return Order.find().frame()


@pytest.mark.usefixtures("orders")
async def test_the_three_expressions_over_an_array_in_one_chain():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    rows = await (
        orders_frame()
        .with_columns(lines=agg.Size(Order.items))
        .filter(agg.Size(Order.items) > 1)
        .group_by(Order.customer.country)
        .agg(
            gold=agg.Sum(agg.When(Order.customer.tier == "gold", 1, 0)),
            units=agg.Sum(agg.ArraySum(Order.items.qty)),
        )
        .sort("country")
        .to_list()
    )
    assert rows == [
        {"country": "DE", "gold": 1, "units": 7},
        {"country": "NL", "gold": 1, "units": 3},
    ]


@pytest.mark.usefixtures("orders")
async def test_an_array_of_objects_is_grouped_by_a_path_after_explode():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    rows = await (
        orders_frame()
        .explode(Order.items)
        .group_by(Order.items.sku)
        .agg(n=agg.Count())
        .sort("sku")
        .to_list()
    )
    assert rows == [
        {"sku": "a", "n": 3},
        {"sku": "b", "n": 3},
        {"sku": "c", "n": 1},
    ]


@pytest.mark.usefixtures("database")
def test_a_typo_in_a_path_through_a_model_raises_with_a_hint():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    with pytest.raises(QueryError) as caught:
        orders_frame().group_by(Order.customer.countri)
    assert str(caught.value) == (
        "Order.customer.countri: no field 'countri' in BuyerPart, "
        "did you mean 'country'?"
    )


@pytest.mark.usefixtures("database")
def test_a_text_path_into_a_nested_object_is_not_checked_but_an_explicit_key_is_allowed():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    unchecked = orders_frame().group_by("customer.cty")
    assert unchecked.agg(n=agg.Count()).get_aggregation_pipeline() == [
        {"$group": {"_id": {"cty": "$customer.cty"}, "n": {"$sum": 1}}},
        {"$project": {"_id": 0, "cty": "$_id.cty", "n": "$n"}},
    ]
    labelled = Labelled.find().frame().group_by(Labelled.labels["anything"])
    assert labelled.agg(n=agg.Count()).get_aggregation_pipeline() == [
        {
            "$group": {
                "_id": {"anything": "$labels.anything"},
                "n": {"$sum": 1},
            }
        },
        {"$project": {"_id": 0, "anything": "$_id.anything", "n": "$n"}},
    ]


@pytest.mark.usefixtures("database")
def test_an_explicit_key_does_not_open_a_name_that_the_model_does_not_know():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    with pytest.raises(UnknownFieldError, match="no field 'countri'"):
        Order.customer["countri"]


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    "build",
    [
        lambda: orders_frame().group_by("plann"),
        lambda: orders_frame().sort("-totl"),
        lambda: orders_frame().filter({"plann": "pro"}),
        lambda: orders_frame().filter({"$or": [{"plann": "pro"}]}),
        lambda: orders_frame().with_columns(
            n=agg.Sum("total").over(sort="placedd")
        ),
        lambda: orders_frame().group_by("plan").agg(n=agg.Sum("totl")),
        lambda: orders_frame().with_columns(n=agg.Upper("planz")),
    ],
    ids=[
        "group_by",
        "sort",
        "filter",
        "filter in or",
        "window sort",
        "accumulator",
        "function",
    ],
)
def test_a_text_name_that_is_not_a_column_raises_with_a_hint(build):
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    with pytest.raises(QueryError, match="did you mean"):
        build()


@pytest.mark.usefixtures("database")
def test_only_the_first_part_of_a_dotted_key_of_a_filter_is_checked():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    assert orders_frame().filter(
        {"customer.cty": "NL"}
    ).get_aggregation_pipeline() == [{"$match": {"customer.cty": "NL"}}]
    with pytest.raises(QueryError, match="did you mean"):
        orders_frame().filter({"custmer.country": "NL"})


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    "build",
    [
        lambda: agg.Sum("$total"),
        lambda: agg.Size("$items"),
    ],
    ids=["Sum", "Size"],
)
def test_a_field_written_with_a_dollar_raises_with_the_hint_to_drop_it(build):
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    with pytest.raises(QueryError) as caught:
        orders_frame().group_by("plan").agg(n=build())
    assert "Write the field without the dollar" in caught.value.beanie_hint


@pytest.mark.usefixtures("database")
def test_a_step_reads_the_columns_as_they_were_before_it():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    with pytest.raises(QueryError, match="made by this same step"):
        orders_frame().with_columns(a=agg.Col("total"), b=agg.Upper("a"))
    with pytest.raises(QueryError, match="made by this same step"):
        orders_frame().select(a=agg.Col("total"), b=agg.Upper("a"))


@pytest.mark.usefixtures("orders")
async def test_a_text_in_a_value_place_of_a_function_is_a_text():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    rows = await (
        orders_frame()
        .limit(1)
        .select(out=agg.Concat("hello", "-", "world"))
        .to_list()
    )
    assert [row["out"] for row in rows] == ["hello-world"]


@pytest.mark.usefixtures("database")
async def test_a_plain_argument_with_a_dollar_is_text_and_not_a_field():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    await Item(name="secrets $").insert()
    rows = await (
        Item.find()
        .frame()
        .select(out=agg.Strip("name", chars="$secret"))
        .to_list()
    )
    assert [row["out"] for row in rows] == [" "]


@pytest.mark.parametrize(
    "build, message, hint",
    [
        (
            lambda: agg.Strip("name", chars=5),
            "chars must be text, got int",
            "Give chars as a plain string.",
        ),
        (
            lambda: agg.FormatDate("placed", format=5),
            "format must be text, got int",
            "Give format as a plain string.",
        ),
        (
            lambda: agg.Round("total", digits=True),
            "digits must be a whole number, got True",
            "Give digits as an int.",
        ),
        (
            lambda: agg.Round("total", digits=1.5),
            "digits must be a whole number, got 1.5",
            "Give digits as an int.",
        ),
    ],
    ids=["chars", "format", "a bool is not a whole number", "a float"],
)
def test_an_argument_of_another_type_raises_with_a_hint(build, message, hint):
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    with pytest.raises(QueryError) as caught:
        build()
    assert str(caught.value) == message
    assert caught.value.beanie_hint == hint


@pytest.mark.usefixtures("database")
def test_a_dictionary_with_an_operator_as_the_first_argument_is_refused():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    with pytest.raises(OperatorValueError):
        agg.Upper({"$toUpper": "$secret"})
    with pytest.raises(OperatorValueError):
        agg.Upper({"$function": {}})


@pytest.mark.usefixtures("orders")
async def test_the_listing_of_buckets_pivot_windows_and_facet():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    top = await orders_frame().top(Order.plan, n=5).to_list()
    assert sorted(tuple(row.values()) for row in top) == [
        ("basic", 2),
        ("pro", 2),
    ]
    counted = await orders_frame().filter({"paid": True}).count("n").to_list()
    assert counted == [{"n": 3}]
    monthly = await (
        orders_frame()
        .time_bucket(Order.placed, "month")
        .agg(revenue=agg.Sum(Order.total))
        .sort("bucket")
        .to_list()
    )
    assert monthly == [
        {"bucket": datetime.datetime(2026, 1, 1), "revenue": 60.0},
        {"bucket": datetime.datetime(2026, 2, 1), "revenue": 40.0},
    ]
    sizes = await (
        orders_frame()
        .bucket(Order.total, boundaries=[0, 25, 100])
        .agg()
        .sort("bucket")
        .to_list()
    )
    assert sizes == [{"bucket": 0, "count": 2}, {"bucket": 25, "count": 2}]
    table = await (
        orders_frame()
        .pivot(
            index=Order.plan,
            on=Order.customer.country,
            value=agg.Sum(Order.total),
        )
        .sort("plan")
        .to_list()
    )
    assert table == [
        {"plan": "basic", "NL": 30.0},
        {"plan": "pro", "DE": 70.0},
    ]


@pytest.mark.usefixtures("orders")
async def test_columns_over_a_window_keep_every_row():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    rows = await (
        orders_frame()
        .with_columns(
            running=agg.Sum(Order.total).over(
                sort=Order.placed, window="running"
            ),
            place=agg.Rank().over(
                partition_by=Order.customer.country, sort="-total"
            ),
            before=agg.Shift(Order.total, -1, default=0).over(
                sort=Order.placed
            ),
            smooth=agg.ExpMovingAvg(Order.total, alpha=0.3).over(
                sort=Order.placed
            ),
        )
        .sort("placed")
        .select("total", "running", "place", "before", "smooth")
        .to_list()
    )
    assert [row["running"] for row in rows] == [10.0, 30.0, 60.0, 100.0]
    assert [row["place"] for row in rows] == [2, 1, 2, 1]
    assert [row["before"] for row in rows] == [0, 10.0, 20.0, 30.0]
    assert [row["smooth"] for row in rows] == pytest.approx(
        [10.0, 13.0, 18.1, 24.67], abs=0.01
    )


@pytest.mark.usefixtures("orders")
async def test_a_facet_gives_several_summaries_in_one_pass():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    rows = await (
        orders_frame()
        .facet(
            total=lambda f: f.count("n"),
            plans=lambda f: f.top(Order.plan, n=3),
        )
        .to_list()
    )
    assert len(rows) == 1
    assert rows[0]["total"] == [{"n": 4}]
    assert sorted(tuple(row.values()) for row in rows[0]["plans"]) == [
        ("basic", 2),
        ("pro", 2),
    ]


@pytest.mark.usefixtures("orders")
async def test_count_always_gives_one_row_and_a_facet_branch_may_give_none():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    nothing = await orders_frame().filter(Order.total > 1000).count().to_list()
    assert nothing == [{"count": 0}]
    rows = await (
        orders_frame()
        .filter(Order.total > 1000)
        .facet(total=lambda f: f.count())
        .to_list()
    )
    assert rows == [{"total": []}]


@pytest.mark.usefixtures("orders")
async def test_a_window_by_days_takes_the_rows_up_to_seven_days_back():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    rows = await (
        orders_frame()
        .with_columns(
            average=agg.Avg("total").over(
                sort=Order.placed, window=agg.Range(-7, 0, unit="day")
            ),
            rolling=agg.Count().over(
                sort=Order.placed, window=agg.Range(-7, 0, unit="day")
            ),
        )
        .sort("placed")
        .select("average", "rolling")
        .to_list()
    )
    assert [(row["average"], row["rolling"]) for row in rows] == [
        (10.0, 1),
        (15.0, 2),
        (20.0, 3),
        (40.0, 1),
    ]


@pytest.mark.usefixtures("orders")
def test_an_exact_median_has_no_window_form_and_the_error_names_approximate():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    with pytest.raises(QueryError, match="approximate=True"):
        orders_frame().with_columns(
            m=agg.Median("total").over(sort="placed", window="running")
        )


@pytest.mark.usefixtures("orders")
def test_first_and_last_in_a_window_need_a_sort():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    with pytest.raises(QueryError, match="sort"):
        orders_frame().with_columns(f=agg.First("total").over(window="all"))


@pytest.mark.usefixtures("orders")
async def test_a_window_without_a_window_argument_takes_the_whole_partition():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    rows = await (
        orders_frame()
        .with_columns(all=agg.Sum("total").over(window="all"))
        .select("all")
        .to_list()
    )
    assert {row["all"] for row in rows} == {100.0}


@pytest.mark.usefixtures("orders")
def test_a_rank_with_two_sort_fields_is_refused_with_a_hint():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    with pytest.raises(QueryError) as caught:
        orders_frame().with_columns(
            place=agg.Rank().over(sort=("-total", "plan"))
        )
    assert "Use one sort key" in caught.value.beanie_hint


@pytest.mark.usefixtures("orders")
async def test_a_window_may_be_a_part_of_an_expression_and_leaves_no_extra_column():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    share = orders_frame().with_columns(
        share=agg.Col("total") / agg.Sum("total").over(window="all")
    )
    rows = await share.sort("placed").to_list()
    assert [row["share"] for row in rows] == pytest.approx(
        [0.1, 0.2, 0.3, 0.4]
    )
    assert not [
        name for row in rows for name in row if name.startswith("__window")
    ]
    stages = share.get_aggregation_pipeline()
    assert "__window_1" in repr(stages)


@pytest.mark.usefixtures("orders")
async def test_a_window_may_come_first_in_a_comparison_of_a_filter():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    rows = await (
        orders_frame()
        .filter(agg.Max("total").over(partition_by="plan") > 25)
        .sort("placed")
        .select("plan", "total")
        .to_list()
    )
    assert [(row["plan"], row["total"]) for row in rows] == [
        ("pro", 30.0),
        ("pro", 40.0),
    ]


@pytest.mark.usefixtures("orders")
def test_the_same_window_written_twice_is_computed_once():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    frame = orders_frame().with_columns(
        a=agg.Col("total") / agg.Sum("total").over(window="all"),
        b=agg.Col("total") * agg.Sum("total").over(window="all"),
    )
    pipeline = repr(frame.get_aggregation_pipeline())
    assert pipeline.count("__window_1") >= 1
    assert "__window_2" not in pipeline


@pytest.mark.usefixtures("orders")
async def test_the_moving_average_with_n_periods_has_alpha_two_over_n_plus_one():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    by_n = await (
        orders_frame()
        .with_columns(ema=agg.ExpMovingAvg("total", n=3).over(sort="placed"))
        .sort("placed")
        .select("ema")
        .to_list()
    )
    by_alpha = await (
        orders_frame()
        .with_columns(
            ema=agg.ExpMovingAvg("total", alpha=0.5).over(sort="placed")
        )
        .sort("placed")
        .select("ema")
        .to_list()
    )
    assert by_n == by_alpha


@pytest.mark.usefixtures("database")
async def test_covariance_and_correlation_use_only_the_rows_where_both_are_numbers():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    collection = Order.get_pymongo_collection()
    base = {
        "plan": "x",
        "paid": True,
        "placed": datetime.datetime(2026, 1, 1),
        "customer": {"country": "NL", "tier": "gold"},
        "items": [],
    }
    await collection.insert_many(
        [
            {**base, "total": 1.0},
            {**base, "total": 2.0},
            {**base, "total": 3.0},
            {**base, "total": "text"},
        ]
    )
    rows = await (
        Order.find()
        .frame()
        .group_by("plan")
        .agg(
            cov=agg.CovPop("total", "total"),
            corr=agg.Corr("total", "total"),
        )
        .to_list()
    )
    assert rows[0]["cov"] == pytest.approx(2 / 3)
    assert rows[0]["corr"] == pytest.approx(1.0)


@pytest.mark.usefixtures("orders")
def test_a_correlation_has_no_window_form():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    with pytest.raises(QueryError):
        orders_frame().with_columns(
            r=agg.Corr("total", "total").over(sort="placed", window="running")
        )


@pytest.mark.usefixtures("orders")
async def test_statistics_std_and_std_pop_and_count_distinct():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    rows = await (
        orders_frame()
        .group_by()
        .agg(
            sample=agg.Std("total"),
            population=agg.StdPop("total"),
            plans=agg.CountDistinct("plan"),
        )
        .to_list()
    )
    assert rows[0]["sample"] == pytest.approx(math.sqrt(500 / 3))
    assert rows[0]["population"] == pytest.approx(math.sqrt(125))
    assert rows[0]["plans"] == 2


@pytest.mark.usefixtures("database")
async def test_a_nan_sorts_first_and_is_not_skipped_by_the_median():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    for value in (math.nan, 1.0, 2.0):
        await Order.get_pymongo_collection().insert_one(
            {
                "plan": "x",
                "paid": True,
                "total": value,
                "placed": datetime.datetime(2026, 1, 1),
                "customer": {"country": "NL", "tier": "gold"},
                "items": [],
            }
        )
    median = await orders_frame().group_by().agg(m=agg.Median("total")).value()
    assert median == 1.0


@pytest.mark.usefixtures("orders")
async def test_drop_and_explode_take_their_options():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    dropped = await orders_frame().drop("items", "customer").limit(1).to_list()
    assert set(dropped[0]) == {"_id", "plan", "paid", "total", "placed"}
    exploded = await (
        orders_frame()
        .explode("items", index="position")
        .sort("placed")
        .limit(2)
        .to_list()
    )
    assert [row["position"] for row in exploded] == [0, 1]


@pytest.mark.usefixtures("orders")
async def test_sample_returns_at_most_the_number_of_rows_asked():
    """docs/frame/analysis.md "Analysis: buckets, pivot, windows, statistics"."""
    rows = await orders_frame().sample(2).to_list()
    assert len(rows) == 2


@pytest.mark.usefixtures("orders")
def test_two_group_keys_with_one_name_are_refused_by_name():
    """docs/frame/analysis.md "Names of group keys"."""
    with pytest.raises(
        QueryError, match="two keys would be named 'sku'; name one of them"
    ):
        orders_frame().group_by("items.sku", sku="plan")
