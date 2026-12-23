"""An integer subscript is a position, against a real database:
`Order.cards[0].number` is the path `cards.0.number`. Each test names what
turns it red: the first, a subscript that drops the position; the others, a
position that is not sent to the database."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.operators import Inc, Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Card(BaseModel):
    number: str
    uses: int = 0


class Order(Document):
    cards: list[Card]


@pytest.fixture
async def orders():
    async with init(Order) as database:
        await Order(cards=[Card(number="1"), Card(number="2")]).insert()
        await Order(cards=[Card(number="2"), Card(number="1")]).insert()
        yield database


async def test_the_subscript_is_the_position_in_the_path(orders):
    assert await Order.count() == 2
    assert str(Order.cards[0].number) == "cards.0.number"
    assert str(Order.cards[1].uses) == "cards.1.uses"


async def test_a_filter_by_position_finds_the_rows(orders):
    first = await Order.find(Order.cards[0].number == "1").to_list()
    second = await Order.find(Order.cards[1].number == "1").to_list()

    assert [o.cards[0].number for o in first] == ["1"]
    assert [o.cards[1].number for o in second] == ["1"]


async def test_an_update_by_position_changes_only_that_element(orders):
    await Order.find(Order.cards[0].number == "1").update(
        Set({Order.cards[1].number: "9"}), Inc({Order.cards[0].uses: 2})
    )

    rows = await Order.find().sort("_id").to_list()
    assert [c.number for c in rows[0].cards] == ["1", "9"]
    assert [c.uses for c in rows[0].cards] == [2, 0]
    assert [c.number for c in rows[1].cards] == ["2", "1"]
