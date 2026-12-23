"""A window value may be part of an expression or a function call: a Frame makes
a temporary column for it, computes the expression in the next stage and
removes the temporary column. The two step form keeps working
(docs/frame/recipes.md "The share of each order in the total",
docs/frame/errors.md "Windows").

Products: a/tea 10, b/tea 30, c/coffee 20."""

import json

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.fields import BeanieObjectId
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


def stages(frame):
    return json.loads(
        json.dumps(frame.get_aggregation_pipeline(), default=str)
    )


async def make_rows():
    for name, category, price in (
        ("a", "tea", 10.0),
        ("b", "tea", 30.0),
        ("c", "coffee", 20.0),
    ):
        await Product(name=name, category=category, price=price).insert()


def by_name(rows, field):
    return {r["name"]: r[field] for r in rows}


def share():
    return agg.Col("price") / agg.Sum("price").over(partition_by="category")


async def test_a_share_of_the_group_is_computed_in_one_step(database):
    await make_rows()
    rows = await (
        Frame(Product)
        .with_columns(share=share())
        .select("name", "share")
        .to_list()
    )
    assert by_name(rows, "share") == {"a": 0.25, "b": 0.75, "c": 1.0}


async def test_the_result_has_no_temporary_column(database):
    await make_rows()
    rows = await Frame(Product).with_columns(share=share()).to_list()
    assert set(rows[0]) == {
        "_id",
        "name",
        "category",
        "price",
        "supplier_id",
        "share",
    }
    columns = Frame(Product).with_columns(share=share()).columns
    assert "share" in columns
    assert not [c for c in columns if c.startswith("__")]


async def test_the_two_step_form_still_works(database):
    await make_rows()
    rows = await (
        Frame(Product)
        .with_columns(total=agg.Sum("price").over(partition_by="category"))
        .with_columns(share=agg.Col("price") / agg.Col("total"))
        .to_list()
    )
    assert by_name(rows, "share") == {"a": 0.25, "b": 0.75, "c": 1.0}


async def test_a_window_inside_a_function_gives_its_value(database):
    await make_rows()
    rows = await (
        Frame(Product)
        .with_columns(
            gap=agg.Round(agg.Avg("price").over(partition_by="category"), 1),
            top=agg.Greatest(
                agg.Col("price"),
                agg.Avg("price").over(partition_by="category"),
            ),
        )
        .to_list()
    )
    assert by_name(rows, "gap") == {"a": 20.0, "b": 20.0, "c": 20.0}
    assert by_name(rows, "top") == {"a": 20.0, "b": 30.0, "c": 20.0}


async def test_a_window_inside_when_gives_its_value(database):
    await make_rows()
    rows = await (
        Frame(Product)
        .with_columns(
            level=agg.When(
                agg.Col("price")
                > agg.Avg("price").over(partition_by="category"),
                "high",
                "low",
            )
        )
        .to_list()
    )
    assert by_name(rows, "level") == {"a": "low", "b": "high", "c": "low"}


async def test_a_window_inside_a_dict_of_op_gives_its_value(database):
    await make_rows()
    rows = await (
        Frame(Product)
        .with_columns(
            diff=agg.Op(
                "$let",
                {
                    "vars": {"m": agg.Avg("price").over(window="all")},
                    "in": {"$subtract": ["$price", "$$m"]},
                },
            )
        )
        .to_list()
    )
    assert by_name(rows, "diff") == {"a": -10.0, "b": 10.0, "c": 0.0}


async def test_a_filter_keeps_the_rows_above_a_window_value(database):
    await make_rows()
    average = agg.Avg("price").over(partition_by="category")
    for condition in (
        agg.Col("price") > average,
        Product.price > average,
    ):
        rows = await Frame(Product).filter(condition).to_list()
        assert [r["name"] for r in rows] == ["b"]


async def test_select_takes_a_window_value(database):
    await make_rows()
    rows = await Frame(Product).select("name", share=share()).to_list()
    assert set(rows[0]) == {"_id", "name", "share"}
    assert by_name(rows, "share") == {"a": 0.25, "b": 0.75, "c": 1.0}


async def test_a_window_with_a_sort_works_in_an_expression(database):
    await make_rows()
    rows = await (
        Frame(Product)
        .with_columns(
            running_share=agg.Col("price")
            / agg.Sum("price").over(
                partition_by="category", sort="name", window="running"
            )
        )
        .to_list()
    )
    assert by_name(rows, "running_share") == {"a": 1.0, "b": 0.75, "c": 1.0}


def test_the_pipeline_has_the_window_stage_the_set_and_the_unset(database):
    pipeline = stages(Frame(Product).with_columns(share=share()))
    assert list(pipeline[0]) == ["$setWindowFields"]
    assert list(pipeline[1]) == ["$set"]
    assert list(pipeline[2]) == ["$unset"]
    temporary = pipeline[2]["$unset"]
    assert len(temporary) == 1
    assert list(pipeline[0]["$setWindowFields"]["output"]) == temporary
    assert pipeline[1]["$set"]["share"] == {
        "$divide": ["$price", "$" + temporary[0]]
    }


def test_the_same_window_written_twice_is_computed_once(database):
    average = agg.Avg("price").over(partition_by="category")
    pipeline = stages(
        Frame(Product).with_columns(z=(agg.Col("price") - average) / average)
    )
    output = pipeline[0]["$setWindowFields"]["output"]
    assert len(output) == 1


def test_different_windows_get_their_own_columns(database):
    pipeline = stages(
        Frame(Product).with_columns(
            z=agg.Col("price") / agg.Sum("price").over(window="all")
            + agg.Avg("price").over(partition_by="category")
        )
    )
    outputs = [
        name
        for stage in pipeline
        if "$setWindowFields" in stage
        for name in stage["$setWindowFields"]["output"]
    ]
    assert len(outputs) == 2
    assert sorted(pipeline[-1]["$unset"]) == sorted(outputs)


def test_a_filter_has_the_window_stage_before_the_match(database):
    pipeline = stages(
        Frame(Product).filter(
            agg.Col("price") > agg.Avg("price").over(window="all")
        )
    )
    assert [list(s)[0] for s in pipeline] == [
        "$setWindowFields",
        "$match",
        "$unset",
    ]


async def test_a_column_of_the_user_with_the_same_kind_of_name_is_kept(
    database,
):
    await make_rows()
    rows = await (
        Frame(Product)
        .with_columns(**{"__window_1": agg.Lit(5)})
        .with_columns(share=share())
        .to_list()
    )
    assert {r["__window_1"] for r in rows} == {5}
    assert by_name(rows, "share") == {"a": 0.25, "b": 0.75, "c": 1.0}


def test_a_window_inside_another_window_is_refused(database):
    inner = agg.Col("price") / agg.Sum("price").over(window="all")
    with pytest.raises(QueryError, match="another window"):
        Frame(Product).with_columns(
            x=agg.Sum(inner).over(partition_by="category")
        )


def test_a_window_where_no_window_is_taken_is_a_clear_error(database):
    with pytest.raises(QueryError, match="with_columns"):
        Frame(Product).fill_null(price=agg.Avg("price").over(window="all"))


def test_a_window_in_a_raw_stage_is_refused_when_the_stages_are_read(database):
    frame = Frame(Product).raw_stage(
        {"$set": {"x": agg.Avg("price").over(window="all")}}
    )
    with pytest.raises(QueryError) as caught:
        frame.get_aggregation_pipeline()
    assert str(caught.value) == (
        "a window value (.over(...)) cannot be used in this step. Make a "
        "column with it first: "
        "with_columns(total=agg.Sum('x').over(window='all')), "
        "then use agg.Col('total') in the step."
    )
    assert caught.value.beanie_hint == (
        "Make a column with the window first, for example "
        "with_columns(total=agg.Sum('x').over(window='all')), then use "
        "agg.Col('total') in the step."
    )


def test_a_whole_window_value_is_still_a_column_of_its_own(database):
    pipeline = stages(
        Frame(Product).with_columns(total=agg.Sum("price").over(window="all"))
    )
    assert [list(s)[0] for s in pipeline] == ["$setWindowFields"]


def top():
    return agg.Max("price").over(partition_by="category")


@pytest.mark.parametrize(
    "build",
    [
        lambda w: w > 5,
        lambda w: w >= 5,
        lambda w: w < 5,
        lambda w: w <= 5,
        lambda w: w == 5,
        lambda w: w != 5,
        lambda w: w + 1,
        lambda w: w - 1,
        lambda w: w * 2,
        lambda w: w / 2,
        lambda w: 1 + w,
        lambda w: 1 - w,
        lambda w: 2 * w,
        lambda w: 2 / w,
        lambda w: w + agg.Col("price"),
    ],
)
def test_a_window_value_has_the_operators_of_an_expression(database, build):
    result = build(top())
    assert isinstance(result, agg.AggExpr)
    pipeline = stages(Frame(Product).with_columns(x=result))
    assert [list(s)[0] for s in pipeline] == [
        "$setWindowFields",
        "$set",
        "$unset",
    ]


async def test_a_filter_takes_the_window_on_the_left(database):
    await make_rows()
    rows = await Frame(Product).filter(top() > 25).to_list()
    assert sorted(r["name"] for r in rows) == ["a", "b"]


async def test_arithmetic_takes_the_window_on_the_left(database):
    await make_rows()
    rows = await (
        Frame(Product)
        .with_columns(half=agg.Sum("price").over(partition_by="category") / 2)
        .to_list()
    )
    assert by_name(rows, "half") == {"a": 20.0, "b": 20.0, "c": 10.0}


def test_the_names_of_a_window_in_a_filter_are_checked_when_it_is_written(
    database,
):
    frame = Frame(Product).filter(top() > 25).select("name")
    kinds = [list(s)[0] for s in stages(frame)]
    assert kinds == ["$setWindowFields", "$match", "$unset", "$project"]


def test_an_unknown_name_in_a_window_of_a_filter_is_refused_at_once(database):
    with pytest.raises(QueryError, match="pricee"):
        Frame(Product).filter(agg.Max("pricee").over(window="all") > 5)
