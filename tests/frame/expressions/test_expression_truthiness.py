"""An aggregation expression (`AggExpr`, `WindowExpr`, `Accumulator` and
comparisons built from them) is a MongoDB expression, not a Python truth value:
evaluating it as a `bool` (directly, in `if`/`not`, in chained comparisons, or
via `in` membership) raises `QueryError` with a hint, while real `Frame`
queries using those expressions continue to run (Decision #1176 A)."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Order(Document):
    category: str
    price: float
    quantity: int = 1


@pytest.fixture
async def database():
    async with init(Order) as database:
        yield database


def _window() -> agg.WindowExpr:
    return agg.Sum(Order.price).over(window="all")


@pytest.mark.parametrize(
    "build",
    [
        lambda: Order.price * 2,
        lambda: agg.Abs(Order.price),
        lambda: agg.When(Order.price > 10, 1, 0),
        lambda: agg.Sum(Order.price),
        lambda: _window(),
        lambda: (Order.price * 2) == 10,
        lambda: (Order.price * 2) != 10,
        lambda: (Order.price * 2) > 10,
        lambda: (Order.price * 2) >= 10,
        lambda: (Order.price * 2) < 10,
        lambda: (Order.price * 2) <= 10,
        lambda: (Order.price * 2) == (Order.price * 2),
        lambda: _window() == 10,
        lambda: _window() != 10,
        lambda: _window() > 10,
        lambda: _window() >= 10,
        lambda: _window() < 10,
        lambda: _window() <= 10,
        lambda: _window() == _window(),
        lambda: _window() == Order.price,
    ],
    ids=[
        "agg-expr-mul",
        "agg-expr-abs",
        "agg-expr-when",
        "accumulator-sum",
        "window-expr",
        "agg-expr-eq",
        "agg-expr-ne",
        "agg-expr-gt",
        "agg-expr-ge",
        "agg-expr-lt",
        "agg-expr-le",
        "agg-expr-eq-agg-expr",
        "window-expr-eq",
        "window-expr-ne",
        "window-expr-gt",
        "window-expr-ge",
        "window-expr-lt",
        "window-expr-le",
        "window-expr-eq-window-expr",
        "window-expr-eq-field",
    ],
)
def test_bool_on_expression_raises_query_error_with_hint(database, build):
    expr = build()
    with pytest.raises(QueryError, match="truth value") as caught:
        bool(expr)

    assert caught.value.beanie_hint
    assert ".filter(" in caught.value.beanie_hint
    assert "agg.When(" in caught.value.beanie_hint


def _branch(value: object) -> bool:
    if value:
        return True
    return False


def test_if_on_accumulator_raises_query_error(database):
    with pytest.raises(QueryError, match="truth value") as caught:
        _branch(agg.Sum(Order.price))

    assert caught.value.beanie_hint
    assert ".filter(" in caught.value.beanie_hint


def test_if_on_window_comparison_raises_query_error(database):
    with pytest.raises(QueryError, match="truth value") as caught:
        _branch(agg.Sum(Order.price).over(window="all") > 10)

    assert caught.value.beanie_hint
    assert ".filter(" in caught.value.beanie_hint


def test_not_on_agg_expr_raises_query_error(database):
    with pytest.raises(QueryError, match="truth value") as caught:
        _ = not (Order.price * 2)

    assert caught.value.beanie_hint


def test_chained_comparison_on_agg_expr_raises_query_error(database):
    with pytest.raises(QueryError, match="truth value") as caught:
        _ = 1 < (Order.price * 2) < 10

    assert caught.value.beanie_hint


def test_chained_comparison_on_window_expr_raises_query_error(database):
    with pytest.raises(QueryError, match="truth value") as caught:
        _ = 1 < _window() < 10

    assert caught.value.beanie_hint


def test_window_in_list_of_other_windows_raises_query_error(database):
    first = agg.Sum(Order.price).over(window="all")
    second = agg.Sum(Order.price).over(partition_by=Order.category)
    with pytest.raises(QueryError, match="truth value") as caught:
        _ = first in [second]

    assert caught.value.beanie_hint


async def test_frame_queries_with_agg_and_window_expressions_succeed(database):
    await Order.insert_many(
        [
            Order(category="books", price=12.0, quantity=2),
            Order(category="books", price=4.0, quantity=1),
            Order(category="music", price=8.0, quantity=3),
        ]
    )

    doubled = (
        await Frame(Order)
        .filter(Order.price * 2 > 10)
        .sort(Order.price)
        .to_list()
    )
    assert [row["price"] for row in doubled] == [8.0, 12.0]

    window_filtered = (
        await Frame(Order)
        .filter(agg.Sum(Order.price).over(partition_by=Order.category) == 8.0)
        .to_list()
    )
    assert [row["category"] for row in window_filtered] == ["music"]

    window_gt = (
        await Frame(Order)
        .filter(agg.Sum(Order.price).over(window="all") > 10)
        .with_columns(
            running=agg.Sum(Order.price).over(
                sort=Order.price, window="running"
            ),
            is_big=agg.When(Order.price * 2 > 10, True, False),
        )
        .sort(Order.price)
        .to_list()
    )
    assert [row["running"] for row in window_gt] == [4.0, 12.0, 24.0]
    assert [row["is_big"] for row in window_gt] == [False, True, True]

    grouped = (
        await Frame(Order)
        .group_by(Order.category)
        .agg(total=agg.Sum(Order.price))
        .sort(Order.category)
        .to_list()
    )
    assert grouped == [
        {"category": "books", "total": 16.0},
        {"category": "music", "total": 8.0},
    ]
