"""A field of a model that the Frame does not read is refused in any step that
takes a field. It was refused as a bare field, in a filter and in a sort, but
a field inside a computed expression (`B.amount + 1`, `agg.When(B.amount > 1, 1, 0)`)
was taken as a column of the Frame's own model without a word. The same error
comes for those too (docs/frame/errors.md "Names")."""

import pytest

from beanie import Document, agg
from beanie.exceptions import QueryError
from beanie.operators import And, Exists, Not
from tests.support.database import init

pytestmark = pytest.mark.feature


class Home(Document):
    amount: int = 0


class Other(Document):
    amount: int = 0
    tags: list[int] = []


@pytest.fixture
async def database():
    async with init(Home, Other) as database:
        yield database


@pytest.fixture
async def frame(database):
    await Home(amount=3).insert()
    await Other(amount=9).insert()
    return Home.find().frame()


def _steps():
    B = Other
    return {
        "operator on a field": lambda f: f.with_columns(x=B.amount + 1),
        "reverse operator": lambda f: f.with_columns(x=1 + B.amount),
        "comparison of a field": lambda f: f.with_columns(x=B.amount > 1),
        "agg.When": lambda f: f.with_columns(x=agg.When(B.amount > 1, 1, 0)),
        "agg.When Not": lambda f: f.with_columns(
            x=agg.When(Not(B.amount > 1), 1, 0)
        ),
        "agg.When And": lambda f: f.with_columns(
            x=agg.When(And(B.amount > 1, Home.amount > 0), 1, 0)
        ),
        "agg.When single And": lambda f: f.with_columns(
            x=agg.When(And(B.amount > 1), 1, 0)
        ),
        "agg.When Exists": lambda f: f.with_columns(
            x=agg.When(Exists(B.amount, True), 1, 0)
        ),
        "agg.When value": lambda f: f.with_columns(
            x=agg.When(Home.amount > 1, B.amount, 0)
        ),
        "agg.Abs": lambda f: f.with_columns(x=agg.Abs(B.amount)),
        "expression in a filter": lambda f: f.filter(
            agg.When(B.amount > 1, 1, 0) > 0
        ),
        "nested expression": lambda f: f.with_columns(x=(B.amount + 1) * 2),
        "sum of an expression": lambda f: f.group_by().agg(
            t=agg.Sum(B.amount + 1)
        ),
        "agg.Size": lambda f: f.with_columns(x=agg.Size(B.tags)),
        "agg.ArraySum": lambda f: f.with_columns(x=agg.ArraySum(B.tags)),
        "select": lambda f: f.select(x=B.amount + 1),
        "group key": lambda f: f.group_by(k=B.amount + 1).agg(c=agg.Count()),
        "sum": lambda f: f.group_by().agg(t=agg.Sum(B.amount)),
        "median": lambda f: f.group_by().agg(t=agg.Median(B.amount)),
        "quantile": lambda f: f.group_by().agg(t=agg.Quantile(B.amount, 0.5)),
        "count distinct": lambda f: f.group_by().agg(
            t=agg.CountDistinct(B.amount)
        ),
        "corr": lambda f: f.group_by().agg(t=agg.Corr(B.amount, Home.amount)),
        "cov": lambda f: f.group_by().agg(t=agg.Cov(Home.amount, B.amount)),
        "window accumulator": lambda f: f.with_columns(
            x=agg.Sum(B.amount).over(window="all")
        ),
        "window partition": lambda f: f.with_columns(
            x=agg.Sum(Home.amount).over(partition_by=B.amount, window="all")
        ),
        "window sort": lambda f: f.with_columns(
            x=agg.Sum(Home.amount).over(sort=B.amount, window="running")
        ),
        "window shift": lambda f: f.with_columns(
            x=agg.Shift(B.amount, 1).over(sort="amount")
        ),
        "window moving average": lambda f: f.with_columns(
            x=agg.ExpMovingAvg(B.amount, alpha=0.5).over(sort="amount")
        ),
    }


@pytest.mark.parametrize("name", sorted(_steps()))
def test_a_field_of_another_model_in_an_expression_is_refused(frame, name):
    with pytest.raises(QueryError, match="belongs to Other") as caught:
        _steps()[name](frame)
    assert "this Frame reads Home" in str(caught.value)
    assert caught.value.beanie_hint


async def test_the_own_model_in_an_expression_runs(frame):
    rows = await frame.with_columns(
        x=Home.amount + 1, y=agg.When(Home.amount > 1, "big", "small")
    ).to_list()
    assert [(row["x"], row["y"]) for row in rows] == [(4, "big")]


async def test_a_model_brought_in_by_a_lookup_runs_in_an_expression(frame):
    rows = await (
        frame.lookup(Other, left_on="amount", right_on="amount", as_="b")
        .with_columns(x=Other.amount + 1)
        .to_list()
    )
    assert len(rows) == 1


async def test_text_names_in_an_expression_are_not_checked(frame):
    rows = await frame.with_columns(x=agg.Col("amount") + 1).to_list()
    assert [row["x"] for row in rows] == [4]


async def test_a_model_brought_in_by_a_join_runs_in_an_expression(frame):
    rows = await (
        frame.join(
            Other, left_on="amount", right_on="amount", how="left", as_="b"
        )
        .with_columns(x=Other.amount + 1)
        .to_list()
    )
    assert len(rows) == 1


async def test_a_model_brought_in_by_a_concat_runs_in_an_expression(frame):
    rows = await frame.concat(Other).with_columns(x=Other.amount + 1).to_list()
    assert len(rows) == 2
    assert 10 in [row.get("x") for row in rows]
