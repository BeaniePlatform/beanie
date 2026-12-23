"""More arguments checked when the step is written: the name of `count`, `top`
with no field, a name that an accumulator needs for itself, a window inside a
window written in a function, a filter whose key is not text, `explode` with an
index and with empty rows (docs/frame/reference.md, docs/frame/errors.md)."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Basket(Document):
    owner: str
    spent: float = 0.0
    items: int = 0
    fruit: list[str] = []


@pytest.fixture
async def database():
    async with init(Basket) as database:
        yield database


def test_count_names_its_column_with_text(database):
    with pytest.raises(QueryError) as caught:
        Frame(Basket).count(3)
    assert str(caught.value) == "count() names its column with text, got int"
    assert caught.value.beanie_hint == (
        "Write a name, for example count('orders'); with no argument the "
        "column is 'count'."
    )


def test_top_needs_a_field(database):
    with pytest.raises(QueryError) as caught:
        Frame(Basket).top()
    assert str(caught.value) == "top needs at least one field"
    assert caught.value.beanie_hint == (
        "Name at least one field, for example top('country', n=5)."
    )


@pytest.mark.parametrize("taken", ["tie__sx", "tie__sy", "tie__sxy"])
def test_a_name_that_corr_needs_for_its_sums_is_refused(database, taken):
    with pytest.raises(QueryError) as caught:
        Frame(Basket).group_by("owner").agg(
            tie=agg.Corr("spent", "items"), **{taken: agg.Count()}
        )
    assert str(caught.value) == (
        f"the name '{taken}' is taken by a hidden sum of 'tie', use another "
        "name"
    )
    assert caught.value.beanie_hint == (
        f"Rename the accumulator '{taken}'; its name is used for the hidden "
        "sum of 'tie'."
    )


@pytest.mark.parametrize(
    "inner",
    [
        lambda window: agg.Abs(window),
        lambda window: window / 2,
    ],
    ids=["in a function", "in an operator"],
)
@pytest.mark.parametrize(
    "put",
    [
        lambda frame, outer: frame.with_columns(total=outer),
        lambda frame, outer: frame.with_columns(total=agg.Abs(outer)),
        lambda frame, outer: frame.select(total=agg.Abs(outer)),
        lambda frame, outer: frame.filter(Basket.spent > outer),
    ],
    ids=["a column", "in a function of a column", "select", "filter"],
)
def test_a_window_inside_a_window_is_refused_where_it_is_written(
    database, inner, put
):
    window = agg.Sum("spent").over(window="all")
    outer = agg.Sum(inner(window)).over(window="all")
    with pytest.raises(QueryError) as caught:
        put(Frame(Basket), outer)
    assert str(caught.value) == (
        "a window value (.over(...)) cannot be inside another window. Make "
        "a column with the inner one first: "
        "with_columns(total=agg.Sum('x').over(window='all')), then use "
        "agg.Col('total') in the outer window."
    )
    assert caught.value.beanie_hint == (
        "Make a column with the window first, for example "
        "with_columns(total=agg.Sum('x').over(window='all')), then use "
        "agg.Col('total') in this step."
    )


def test_a_key_of_a_filter_that_is_not_text_is_refused(database):
    with pytest.raises(QueryError) as caught:
        Frame(Basket).filter({3: 1})
    assert str(caught.value) == (
        "the keys of a filter are text (field names), got 3"
    )
    assert caught.value.beanie_hint == (
        "Use field names as text keys, or comparisons such as "
        "Model.field == 1."
    )


@pytest.fixture
async def baskets(database):
    await Basket.insert_many(
        [
            Basket(owner="Alice", spent=10, items=1, fruit=["pear", "fig"]),
            Basket(owner="Bob", spent=30, items=5, fruit=[]),
            Basket(owner="Carol", spent=20, items=3),
        ]
    )


@pytest.mark.usefixtures("baskets")
async def test_explode_with_an_index_numbers_the_elements():
    rows = await Frame(Basket).explode("fruit", index="place").to_list()
    assert sorted(
        (row["owner"], row["fruit"], row["place"]) for row in rows
    ) == [
        ("Alice", "fig", 1),
        ("Alice", "pear", 0),
    ]


@pytest.mark.usefixtures("baskets")
async def test_explode_keeps_a_row_without_elements_when_it_is_asked_to():
    rows = await Frame(Basket).explode("fruit", keep_empty=True).to_list()
    assert sorted((row["owner"], row.get("fruit")) for row in rows) == [
        ("Alice", "fig"),
        ("Alice", "pear"),
        ("Bob", None),
        ("Carol", None),
    ]


def test_explode_refuses_an_empty_index_name(database):
    with pytest.raises(QueryError) as caught:
        Frame(Basket).explode("fruit", index="")
    assert str(caught.value) == (
        "index of explode must be a column name, not an empty text"
    )


@pytest.mark.usefixtures("baskets")
async def test_a_condition_inside_an_or_inside_an_and_picks_the_rows():
    rows = await (
        Frame(Basket)
        .filter(
            (Basket.spent > 25) | ((Basket.items > 2) & (Basket.spent < 25))
        )
        .to_list()
    )
    assert sorted(row["owner"] for row in rows) == ["Bob", "Carol"]
