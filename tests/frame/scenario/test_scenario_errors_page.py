"""docs/frame/errors.md: the message of every example of the page, as the page
prints it, and the plans of the explain examples."""

import datetime
from typing import Annotated

import pytest
from pydantic import BaseModel, Field
from pymongo.errors import OperationFailure

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import Indexed, PydanticObjectId
from beanie.queries import Frame
from tests.support.database import init, require_server_version

pytestmark = pytest.mark.scenario


class CustomerPart(BaseModel):
    country: str
    tier: str


class Order(Document):
    status: Annotated[str, Indexed()]
    total: float
    placed: datetime.datetime
    customer: CustomerPart
    customer_id: PydanticObjectId | None = None


class Product(Document):
    name: str
    full: str = Field(alias="fn")


@pytest.fixture
async def database():
    async with init(Order, Product) as database:
        yield database


@pytest.mark.usefixtures("database")
def test_a_typo_in_a_text_name_has_a_hint():
    """docs/frame/errors.md "Names"."""
    with pytest.raises(QueryError) as caught:
        Order.find().frame().group_by("statuss")
    assert str(caught.value) == (
        "'statuss' is not a field of the model or a column of an earlier "
        "step; did you mean 'status'?"
    )


@pytest.mark.usefixtures("database")
def test_a_typo_in_a_nested_field_has_a_hint():
    """docs/frame/errors.md "Names"."""
    with pytest.raises(QueryError) as caught:
        Order.find().frame().sort(Order.customer.countri)
    assert str(caught.value) == (
        "Order.customer.countri: no field 'countri' in CustomerPart, "
        "did you mean 'country'?"
    )


@pytest.mark.usefixtures("database")
def test_the_python_name_of_an_aliased_field_is_not_a_column():
    """docs/frame/errors.md "Names"."""
    with pytest.raises(QueryError) as caught:
        Product.find().frame().select("full")
    assert str(caught.value) == (
        "'full' is not a column of the result, the field is stored as 'fn'; "
        "write the model field or 'fn'"
    )


@pytest.mark.usefixtures("database")
async def test_the_model_field_and_the_stored_name_both_work():
    """docs/frame/errors.md "Names"."""
    await Product(name="ham", fn="Ham, whole").insert()
    by_field = await Product.find().frame().select(Product.full).to_list()
    by_stored_name = await Product.find().frame().select("fn").to_list()
    assert [row["fn"] for row in by_field] == ["Ham, whole"]
    assert [row["fn"] for row in by_stored_name] == ["Ham, whole"]


@pytest.mark.usefixtures("database")
def test_a_column_made_by_a_step_is_not_there_for_the_same_step():
    """docs/frame/errors.md "Names"."""
    with pytest.raises(QueryError) as caught:
        Order.find().frame().with_columns(a=agg.Col("total"), b=agg.Upper("a"))
    assert str(caught.value).startswith(
        "'a' is made by this same step, so it is not there yet. "
        "Make it in one step and use it in the next."
    )


@pytest.mark.usefixtures("database")
def test_a_text_that_names_a_field_is_refused_as_a_value():
    """docs/frame/errors.md "A text that is a name"."""
    with pytest.raises(QueryError) as caught:
        Order.find().frame().with_columns(label="status")
    assert str(caught.value) == (
        "'status' is a field of the model, and a plain text is a value here. "
        "To read the field use agg.Col('status') or the model attribute, "
        "to write the text use agg.Lit('status')."
    )
    assert caught.value.beanie_hint == (
        "Use agg.Col(name) to read the field, or agg.Lit(text) to write the text."
    )


@pytest.mark.usefixtures("database")
async def test_the_two_ways_out_of_a_text_that_is_a_name_work():
    """docs/frame/errors.md "A text that is a name"."""
    await Order(
        status="paid",
        total=1.0,
        placed=datetime.datetime(2026, 3, 1),
        customer=CustomerPart(country="NL", tier="gold"),
    ).insert()
    rows = await (
        Order.find()
        .frame()
        .with_columns(copied=Order.status, word=agg.Lit("status"))
        .select("copied", "word")
        .to_list()
    )
    assert [(row["copied"], row["word"]) for row in rows] == [
        ("paid", "status")
    ]


@pytest.mark.usefixtures("database")
def test_a_group_key_that_is_an_expression_needs_a_name():
    """docs/frame/errors.md "Group keys"."""
    with pytest.raises(QueryError) as caught:
        Order.find().frame().group_by(agg.Year(Order.placed))
    assert str(caught.value) == (
        "a key that is an expression needs a name, "
        "for example group_by(year=agg.Year(Order.placed))"
    )


@pytest.mark.usefixtures("database")
def test_two_group_keys_with_one_name_are_refused():
    """docs/frame/errors.md "Group keys"."""
    with pytest.raises(QueryError) as caught:
        Order.find().frame().group_by(
            "customer.country", Order.status, status=Order.status
        )
    assert str(caught.value) == (
        "two keys would be named 'status'; name one of them, "
        "for example group_by(status_2=...)"
    )


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    "step, expected, hint",
    [
        (
            lambda: Order.find().frame().drop_nulls(),
            "drop_nulls needs at least one field",
            "Name the fields to check, for example drop_nulls('email').",
        ),
        (
            lambda: Order.find().frame().bucket(Order.total),
            "bucket needs boundaries or auto",
            "Pass boundaries=[...] for fixed ranges, or auto=5 for about equal ranges.",
        ),
        (
            lambda: (
                Order.find()
                .frame()
                .pivot(index="status", on="status", value=agg.Sum("total"))
            ),
            "index and on must be different fields",
            "Use two different fields: index is the row key, on is the column to spread.",
        ),
        (
            lambda: (
                Order.find()
                .frame()
                .join(Product, left_on="status", how="outer")
            ),
            "how must be 'inner' or 'left', got 'outer'",
            "Use how='inner' or how='left'.",
        ),
    ],
    ids=["drop_nulls", "bucket", "pivot", "join"],
)
def test_a_step_without_what_it_needs_says_so(step, expected, hint):
    """docs/frame/errors.md "Steps that need arguments"."""
    with pytest.raises(QueryError) as caught:
        step()
    assert str(caught.value) == expected
    assert caught.value.beanie_hint == hint


@pytest.mark.usefixtures("database")
def test_a_window_without_a_sort_says_so():
    """docs/frame/errors.md "Windows"."""
    with pytest.raises(QueryError) as caught:
        agg.Sum(Order.total).over(window="running")
    assert str(caught.value).startswith("this window needs a sort: a running")


@pytest.mark.usefixtures("database")
def test_count_distinct_has_no_window_form():
    """docs/frame/errors.md "Windows"."""
    with pytest.raises(QueryError, match="CountDistinct has no window form"):
        agg.CountDistinct("status").over(sort="placed")


@pytest.mark.usefixtures("database")
def test_a_range_window_needs_one_sort_field():
    """docs/frame/errors.md "Windows"."""
    with pytest.raises(
        QueryError, match="a Range window needs one sort field"
    ):
        agg.Sum("total").over(
            sort=["placed", "total"], window=agg.Range(-1, 0)
        )


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    "build",
    [
        lambda: Frame(Order).with_columns(
            share=agg.Sum(
                Order.total / agg.Sum(Order.total).over(window="all")
            ).over(partition_by="customer")
        ),
        lambda: agg.Sum(agg.Sum(Order.total).over(window="all")),
    ],
    ids=["inside another window", "input of an accumulator"],
)
def test_a_window_inside_a_window_is_refused_where_it_is_written(build):
    """docs/frame/errors.md "A window inside another window, or in a step with no place for one"."""
    with pytest.raises(
        QueryError, match=r"a window value \(\.over\(\.\.\.\)\) cannot"
    ):
        build()


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(
    "build, expected, hint",
    [
        (
            lambda: Frame(Order).forward_fill("total", sort=[]),
            "forward_fill needs a sort, for example sort='day'",
            "Give forward_fill a sort, for example sort='day'.",
        ),
        (
            lambda: Frame(Order).densify("placed", step=0, unit="day"),
            "step must be a number above 0, got 0",
            "Give a step above 0, for example `step=1`.",
        ),
        (
            lambda: Frame(Order).densify("placed", step=1, unit="days"),
            "unit must be one of year, quarter, month, week, day, hour, minute, second, millisecond, got 'days'",
            "Use one of the units named in the message, for example 'day'.",
        ),
        (
            lambda: Frame(Order).densify(
                "placed", step=1, unit="day", bounds="partition"
            ),
            "bounds='partition' needs partition_by, or use bounds='full'",
            "Add partition_by to partition the window, or use bounds='full' for the whole table.",
        ),
        (
            lambda: agg.ExpMovingAvg("total", alpha=2),
            "alpha is a number above 0 and below 1, got 2",
            "Example: `alpha=0.3`.",
        ),
        (
            lambda: agg.ExpMovingAvg("total", alpha=0.5, n=3),
            "ExpMovingAvg takes alpha (0 to 1, not including) or n (a number of periods), one of them",
            "Example: agg.ExpMovingAvg(Order.price, alpha=0.3) or n=10.",
        ),
    ],
    ids=["forward_fill", "step", "unit", "bounds", "alpha", "alpha and n"],
)
def test_the_fills_and_the_series_refuse_a_wrong_argument(
    build, expected, hint
):
    """docs/frame/errors.md "Fills and series"."""
    with pytest.raises(QueryError) as caught:
        build()
    assert str(caught.value) == expected
    assert caught.value.beanie_hint == hint


def test_an_operator_without_a_dollar_is_refused():
    """docs/frame/errors.md "Your own operators"."""
    with pytest.raises(QueryError) as caught:
        agg.Op("toUpper", "x")
    assert str(caught.value) == (
        "an operator is written like '$toUpper', got 'toUpper'"
    )


def test_an_operator_that_runs_javascript_is_refused():
    """docs/frame/errors.md "Your own operators"."""
    with pytest.raises(QueryError) as caught:
        agg.Op("$function", {})
    assert str(caught.value) == (
        "$function runs JavaScript on the server and is not allowed"
    )


@pytest.mark.usefixtures("database")
async def test_value_needs_one_row_and_one_column():
    """docs/frame/errors.md "value() and explain()"."""
    await Order(
        status="paid",
        total=1.0,
        placed=datetime.datetime(2026, 3, 1),
        customer=CustomerPart(country="NL", tier="gold"),
    ).insert()
    await Order(
        status="open",
        total=2.0,
        placed=datetime.datetime(2026, 3, 2),
        customer=CustomerPart(country="NL", tier="gold"),
    ).insert()
    with pytest.raises(QueryError) as none:
        await (
            Order.find()
            .frame()
            .filter(Order.status == "zzz")
            .select("total")
            .value()
        )
    assert str(none.value).startswith("value() needs one row, got none")
    with pytest.raises(QueryError) as many:
        await Order.find().frame().select("total").value()
    assert str(many.value).startswith(
        "value() needs one row, got more than one"
    )
    with pytest.raises(QueryError) as columns:
        await Order.find().frame().select("total", "status").limit(1).value()
    assert str(columns.value).startswith(
        "value() needs one column, got status, total"
    )


@pytest.mark.usefixtures("database")
async def test_explain_refuses_an_unknown_verbosity():
    """docs/frame/errors.md "value() and explain()"."""
    with pytest.raises(QueryError) as caught:
        await Order.find().frame().explain(verbosity="loud")
    assert str(caught.value) == (
        "verbosity is one of queryPlanner, executionStats, "
        "allPlansExecution, got 'loud'"
    )


@pytest.mark.usefixtures("database")
async def test_a_range_window_over_an_object_id_fails_on_the_server():
    """docs/frame/errors.md "Errors from MongoDB"."""
    await Order(
        status="paid",
        total=1.0,
        placed=datetime.datetime(2026, 3, 1),
        customer=CustomerPart(country="NL", tier="gold"),
    ).insert()
    frame = (
        Order.find()
        .frame()
        .with_columns(
            n=agg.Sum("total").over(sort="_id", window=agg.Range(-1, 0))
        )
    )
    with pytest.raises(OperationFailure) as caught:
        await frame.to_list()
    assert (
        "Expected the sortBy field to be a number, but it was objectId"
        in str(caught.value.__cause__)
    )


@pytest.mark.usefixtures("database")
async def test_a_window_by_value_over_a_date_works():
    """docs/frame/errors.md "Errors from MongoDB"."""
    await Order(
        status="paid",
        total=1.0,
        placed=datetime.datetime(2026, 3, 1),
        customer=CustomerPart(country="NL", tier="gold"),
    ).insert()
    rows = await (
        Order.find()
        .frame()
        .with_columns(
            n=agg.Sum("total").over(
                sort="placed", window=agg.Range(-1, 0, unit="day")
            )
        )
        .to_list()
    )
    assert [row["n"] for row in rows] == [1.0]


@pytest.mark.usefixtures("database")
async def test_an_approximate_median_in_a_window_needs_mongodb_seven(database):
    """docs/frame/errors.md "Errors from MongoDB"."""
    await require_server_version(database.client, (7, 0))
    await Order(
        status="paid",
        total=1.0,
        placed=datetime.datetime(2026, 3, 1),
        customer=CustomerPart(country="NL", tier="gold"),
    ).insert()
    rows = await (
        Order.find()
        .frame()
        .with_columns(
            m=agg.Median("total", approximate=True).over(
                sort="placed", window="running"
            )
        )
        .to_list()
    )
    assert [row["m"] for row in rows] == [1.0]


@pytest.fixture
async def two_hundred_orders(database):
    statuses = [f"state{index}" for index in range(10)]
    statuses[0] = "paid"
    await Order.insert_many(
        [
            Order(
                status=statuses[index % 10],
                total=float(index + 1),
                placed=datetime.datetime(2026, 3, 1),
                customer=CustomerPart(country="NL", tier="gold"),
            )
            for index in range(200)
        ]
    )


def text_of(plan):
    return repr(plan)


@pytest.mark.usefixtures("two_hundred_orders")
async def test_a_filter_on_an_indexed_field_uses_the_index_and_another_reads_everything():
    """docs/frame/errors.md "Reading explain()"."""
    indexed = await (
        Order.find()
        .frame()
        .filter(Order.status == "paid")
        .group_by("status")
        .agg(n=agg.Count())
        .explain()
    )
    assert "IXSCAN" in text_of(indexed)
    assert "status_1" in text_of(indexed)
    assert "COLLSCAN" not in text_of(indexed)
    plain = await (
        Order.find()
        .frame()
        .filter(Order.total > 150)
        .group_by("status")
        .agg(n=agg.Count())
        .explain()
    )
    assert "COLLSCAN" in text_of(plain)
    assert "IXSCAN" not in text_of(plain)


@pytest.mark.usefixtures("two_hundred_orders")
async def test_a_filter_after_a_group_by_still_reads_the_whole_collection():
    """docs/frame/errors.md "Reading explain()"."""
    plan = await (
        Order.find()
        .frame()
        .group_by("status")
        .agg(n=agg.Count())
        .filter({"n": {"$gt": 1}})
        .explain()
    )
    assert "COLLSCAN" in text_of(plan)


def examined(plan):
    found = {}

    def walk(value):
        if isinstance(value, dict):
            for key, inner in value.items():
                if key in ("totalKeysExamined", "totalDocsExamined"):
                    found[key] = inner
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(plan)
    return found


@pytest.mark.usefixtures("two_hundred_orders")
async def test_how_much_was_read_for_an_indexed_filter_and_for_one_without_an_index():
    """docs/frame/errors.md "How much was read"."""
    indexed = await (
        Order.find()
        .frame()
        .filter(Order.status == "paid")
        .group_by("status")
        .agg(n=agg.Count())
        .explain(verbosity="executionStats")
    )
    assert examined(indexed) == {
        "totalKeysExamined": 20,
        "totalDocsExamined": 0,
    }
    plain = await (
        Order.find()
        .frame()
        .filter(Order.total > 150)
        .group_by("status")
        .agg(n=agg.Count())
        .explain(verbosity="executionStats")
    )
    assert examined(plain) == {
        "totalKeysExamined": 0,
        "totalDocsExamined": 200,
    }
