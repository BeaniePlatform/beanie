"""A dict or list without expressions in `select(x=...)` is a value (a
`$literal`), not a nested projection; a dict with an expression is still
computed, and a dollar text inside a literal dict is kept as it is
(docs/frame/columns.md "select")."""

import json

import pytest

from beanie import Document, agg
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Literal(Document):
    name: str
    price: float = 0


@pytest.fixture
async def database():
    async with init(Literal) as database:
        yield database


@pytest.fixture
async def stored(database):
    await Literal(name="a", price=1).insert()
    await Literal(name="b", price=5).insert()


def stages(frame):
    return json.loads(json.dumps(frame.get_aggregation_pipeline()))


def test_a_dict_in_select_is_a_literal(database):
    frame = Frame(Literal).select("name", x={"a": 1})
    assert stages(frame)[-1]["$project"]["x"] == {"$literal": {"a": 1}}
    assert frame.columns is not None
    assert "x" in frame.columns


def test_a_list_in_select_is_a_literal(database):
    frame = Frame(Literal).select("name", x=[1, 2])
    assert stages(frame)[-1]["$project"]["x"] == {"$literal": [1, 2]}


async def test_a_dict_in_select_gives_the_column(stored):
    rows = (
        await Frame(Literal).select("name", x={"a": 1}).sort("name").to_list()
    )
    assert [row["x"] for row in rows] == [{"a": 1}, {"a": 1}]


def test_a_dict_with_an_expression_in_select_is_still_computed(database):
    frame = Frame(Literal).select(x={"p": agg.Col("price")})
    assert stages(frame)[-1]["$project"]["x"] == {"p": "$price"}


async def test_a_dollar_text_in_a_literal_dict_is_kept_as_it_is(stored):
    rows = (
        await Frame(Literal)
        .select("name", x={"a": "$price"}, y=["$price"])
        .sort("name")
        .to_list()
    )
    assert rows[0]["x"] == {"a": "$price"}
    assert rows[0]["y"] == ["$price"]
