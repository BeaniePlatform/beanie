"""A `$[name]` path needs an array filter, checked where the request is built
with the `array_filters` of ALL chained update() calls (docs/odm/update.md,
"Elements of a list"); a wrong `array_filters` value says what it must be."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import UpdateError
from beanie.fields import where
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Line(BaseModel):
    number: int = 0


class Basket(Document):
    lines: list[Line] = []
    label: str = ""


@pytest.fixture
async def database():
    async with init(Basket) as database:
        await Basket(
            lines=[Line(number=1), Line(number=5), Line(number=9)]
        ).insert()
        yield database


async def numbers():
    return [line.number for line in (await Basket.find_one()).lines]


async def test_a_filter_given_in_a_later_chained_call_works(database):
    query = Basket.find_one().update(Set({"lines.$[c].number": 0}))
    await query.update(
        Set({Basket.label: "x"}), array_filters=[{"c.number": {"$gt": 4}}]
    )
    assert await numbers() == [1, 0, 0]


async def test_the_same_with_where(database):
    query = Basket.find_one().update(Set({where(Basket.lines, "c").number: 0}))
    await query.update(
        Set({Basket.label: "x"}), array_filters=[{"c.number": {"$gt": 4}}]
    )
    assert await numbers() == [1, 0, 0]


async def test_a_missing_filter_is_still_refused_before_the_request(database):
    with pytest.raises(UpdateError) as caught:
        await Basket.find_one().update(
            Set({where(Basket.lines, "c").number: 0})
        )
    assert "'c'" in str(caught.value)
    assert caught.value.beanie_hint
    assert await numbers() == [1, 5, 9]


async def test_a_dict_instead_of_a_list_of_filters_says_so(database):
    with pytest.raises(UpdateError) as caught:
        await Basket.find_one().update(
            Set({where(Basket.lines, "c").number: 0}),
            array_filters={"c.number": 1},
        )
    assert "list" in caught.value.beanie_hint
    assert "no filter" not in str(caught.value)


@pytest.mark.parametrize(
    "bad_filters",
    [({"c.number": 1},), ()],
    ids=["non-empty tuple", "empty tuple"],
)
async def test_a_tuple_instead_of_a_list_of_filters_says_so(
    database, bad_filters
):
    with pytest.raises(UpdateError) as caught:
        await Basket.find_one().update(
            Set({where(Basket.lines, "c").number: 0}),
            array_filters=bad_filters,
        )
    assert "must be a list of filters" in str(caught.value)
    assert "tuple" in str(caught.value)
    assert "list" in (caught.value.beanie_hint or "")
    assert "no filter" not in str(caught.value)


async def test_the_chained_form_works_for_update_many(database):
    await Basket(lines=[Line(number=7)]).insert()
    query = Basket.find_all().update_many(Set({"lines.$[c].number": 0}))
    await query.update(
        Set({Basket.label: "x"}), array_filters=[{"c.number": {"$gt": 4}}]
    )
    rows = await Basket.find_all().to_list()
    assert sorted([line.number for line in row.lines] for row in rows) == [
        [0],
        [1, 0, 0],
    ]


async def test_the_chained_form_works_with_upsert(database):
    query = Basket.find_one(Basket.label == "none").upsert(
        Set({"lines.$[c].number": 0}), on_insert=Basket(label="new")
    )
    await query.update(
        Set({Basket.label: "x"}), array_filters=[{"c.number": {"$gt": 4}}]
    )
    assert await numbers() == [1, 5, 9]
    assert await Basket.find(Basket.label == "new").count() == 1


async def test_the_chained_form_works_on_a_bulk_writer(database):
    async with BulkWriter() as writer:
        query = Basket.find_one().update(Set({"lines.$[c].number": 0}))
        await query.update(
            Set({Basket.label: "x"}),
            array_filters=[{"c.number": {"$gt": 4}}],
            bulk_writer=writer,
        )
    assert await numbers() == [1, 0, 0]
