"""Two columns in one expression and a window over all rows (docs/frame/columns.md
"filter", "with_columns", "Functions"). A comparison of two fields is a
comparison of columns: the second field is never sent as the text of its name,
which matched nothing and raised no error. Arithmetic, `When`, accumulators and
windows that read more than one column, and the windows that need no sort.

Pipeline shapes are compared as plain data (a field object compares equal to
anything), so a stage is turned into json first."""

import json

import pytest

from beanie import Document, agg
from tests.support.database import init

pytestmark = pytest.mark.feature


class Counter(Document):
    """`increment` is the number i of the row, `integer` is i // 3."""

    increment: int
    integer: int
    string: str = ""


class Product(Document):
    name: str
    category: str
    price: float


@pytest.fixture
async def database():
    async with init(Counter, Product) as database:
        yield database


@pytest.fixture
async def counted(database):
    for number in range(10):
        await Counter(increment=number, integer=number // 3).insert()


def stages(frame):
    # A field object compares equal to anything (its == builds a query
    # operator, which is truthy), so the pipeline is turned into plain data
    # before it is compared.
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


# ---- two fields in one comparison or expression


def test_a_comparison_of_two_columns_compares_the_fields(database):
    frame = Counter.find().frame().filter(Counter.increment > Counter.integer)
    assert stages(frame) == [
        {"$match": {"$expr": {"$gt": ["$increment", "$integer"]}}}
    ]


@pytest.mark.parametrize(
    "make, operator",
    [
        (lambda: Counter.increment >= Counter.integer, "$gte"),
        (lambda: Counter.increment < Counter.integer, "$lt"),
        (lambda: Counter.increment <= Counter.integer, "$lte"),
        (lambda: Counter.increment != Counter.integer, "$ne"),
    ],
)
def test_every_comparison_of_two_columns_builds_its_operator(
    database, make, operator
):
    assert stages(Counter.find().frame().filter(make())) == [
        {"$match": {"$expr": {operator: ["$increment", "$integer"]}}}
    ]


def test_a_comparison_with_a_value_is_unchanged(database):
    assert (Counter.increment > 3).query == {"increment": {"$gt": 3}}
    assert stages(Counter.find().frame().filter(Counter.increment > 3)) == [
        {"$match": {"increment": {"$gt": 3}}}
    ]


def test_a_text_value_stays_a_text(database):
    # A plain string is a value, only a field object is a column.
    assert stages(
        Counter.find().frame().filter(Counter.string > "integer")
    ) == [{"$match": {"string": {"$gt": "integer"}}}]


@pytest.mark.parametrize(
    "make, operator",
    [
        (lambda: Counter.increment * Counter.integer, "$multiply"),
        (lambda: Counter.increment + Counter.integer, "$add"),
        (lambda: Counter.increment - Counter.integer, "$subtract"),
        (lambda: Counter.increment / Counter.integer, "$divide"),
    ],
)
def test_arithmetic_of_two_columns_builds_the_operator(
    database, make, operator
):
    frame = Counter.find().frame().with_columns(x=make())
    assert stages(frame) == [
        {"$set": {"x": {operator: ["$increment", "$integer"]}}}
    ]


def test_an_expression_next_to_a_column_builds_one_expression(database):
    frame = (
        Counter.find()
        .frame()
        .with_columns(x=(Counter.increment * 2) + Counter.integer)
    )
    assert stages(frame) == [
        {
            "$set": {
                "x": {
                    "$add": [
                        {"$multiply": ["$increment", 2]},
                        "$integer",
                    ]
                }
            }
        }
    ]


def test_a_column_on_the_left_of_an_expression_is_subtracted_from(database):
    frame = (
        Counter.find()
        .frame()
        .with_columns(x=Counter.integer - agg.Col("increment"))
    )
    assert stages(frame) == [
        {"$set": {"x": {"$subtract": ["$integer", "$increment"]}}}
    ]


def test_two_columns_inside_an_accumulator_are_read(database):
    frame = (
        Counter.find()
        .frame()
        .group_by(Counter.string)
        .agg(x=agg.Sum(Counter.increment * Counter.integer))
    )
    group = stages(frame)[0]["$group"]
    assert group["x"] == {"$sum": {"$multiply": ["$increment", "$integer"]}}


def test_a_when_with_two_columns_builds_the_condition(database):
    frame = (
        Counter.find()
        .frame()
        .with_columns(x=agg.When(Counter.increment > Counter.integer, 1, 0))
    )
    assert stages(frame) == [
        {
            "$set": {
                "x": {
                    "$cond": [
                        {"$gt": ["$increment", "$integer"]},
                        1,
                        0,
                    ]
                }
            }
        }
    ]


def test_the_operator_of_two_columns_is_a_query(database):
    operator = Counter.increment > Counter.integer
    assert operator.query == {"$expr": {"$gt": ["$increment", "$integer"]}}


async def test_a_filter_of_two_columns_returns_the_rows(counted):
    # increment is i, integer is i // 3: they differ for i = 1 to 9.
    rows = await (
        Counter.find()
        .frame()
        .filter(Counter.increment > Counter.integer)
        .count("n")
        .to_list()
    )
    assert rows == [{"n": 9}]
    found = await Counter.find(Counter.increment > Counter.integer).count()
    assert found == 9


async def test_arithmetic_of_two_columns_gives_the_numbers(counted):
    rows = await (
        Counter.find()
        .frame()
        .with_columns(diff=Counter.increment - Counter.integer)
        .select("increment", "integer", "diff")
        .to_list()
    )
    assert len(rows) == 10
    for row in rows:
        assert row["diff"] == row["increment"] - row["integer"]


# ---- a window over all rows


def test_a_window_over_all_rows_needs_no_sort(database):
    frame = (
        Product.find()
        .frame()
        .with_columns(all=agg.Sum(Product.price).over(window="all"))
    )
    assert stages(frame) == [
        {
            "$setWindowFields": {
                "output": {
                    "all": {
                        "$sum": "$price",
                        "window": {"documents": ["unbounded", "unbounded"]},
                    }
                }
            }
        }
    ]


def test_a_window_with_no_window_needs_no_sort(database):
    frame = (
        Product.find().frame().with_columns(all=agg.Sum(Product.price).over())
    )
    assert stages(frame) == [
        {"$setWindowFields": {"output": {"all": {"$sum": "$price"}}}}
    ]


def test_a_window_over_all_rows_in_a_partition(database):
    frame = (
        Product.find()
        .frame()
        .with_columns(
            all=agg.Sum(Product.price).over(
                partition_by=Product.category, window="all"
            )
        )
    )
    stage = stages(frame)[0]["$setWindowFields"]
    assert stage["partitionBy"] == "$category"
    assert "sortBy" not in stage


@pytest.mark.parametrize("window", ["running", 3, (-2, 0)])
def test_a_moving_window_still_needs_a_sort(database, window):
    with pytest.raises(ValueError, match="sort"):
        agg.Sum(Product.price).over(window=window)


def test_the_error_says_which_windows_need_a_sort(database):
    with pytest.raises(ValueError, match="running"):
        agg.Sum(Product.price).over(window="running")


async def test_a_window_over_all_rows_gives_the_share_of_the_total(counted):
    rows = await (
        Counter.find()
        .frame()
        .group_by(Counter.integer)
        .agg(n=agg.Count())
        .with_columns(all=agg.Sum("n").over(window="all"))
        .to_list()
    )
    assert {row["all"] for row in rows} == {10}


# ---- equality of two columns


def test_equality_of_two_columns_builds_the_comparison(database):
    frame = Counter.find().frame().filter(Counter.increment == Counter.integer)
    assert stages(frame) == [
        {"$match": {"$expr": {"$eq": ["$increment", "$integer"]}}}
    ]


def test_equality_of_two_columns_in_a_when(database):
    frame = (
        Counter.find()
        .frame()
        .with_columns(x=agg.When(Counter.increment == Counter.integer, 1, 0))
    )
    assert stages(frame) == [
        {"$set": {"x": {"$cond": [{"$eq": ["$increment", "$integer"]}, 1, 0]}}}
    ]


def test_equality_with_a_value_is_unchanged(database):
    assert (Counter.increment == 3).query == {"increment": 3}
    assert (Counter.string == "integer").query == {"string": "integer"}


async def test_equality_of_two_columns_returns_the_rows(counted):
    # increment is i and integer is i // 3: they are equal only for i = 0.
    rows = await (
        Counter.find()
        .frame()
        .filter(Counter.increment == Counter.integer)
        .count("n")
        .to_list()
    )
    assert rows == [{"n": 1}]
    assert (
        await Counter.find(Counter.increment == Counter.integer).count() == 1
    )
    assert (
        await Counter.find(Counter.increment != Counter.integer).count() == 9
    )
