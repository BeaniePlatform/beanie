"""`paginate()` refuses a sort it cannot page by a cursor (a list field, a
path through a list of models) and a projection that leaves the sort field
out, before it reads anything."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Price(BaseModel):
    price: int


class Entry(Document):
    tags: list[int] = []
    first: int = 0
    items: list[Price] = []


class OnlyId(BaseModel):
    id: int | None = None


class Vehicle(Document):
    wheels: int = 0

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int = 0


@pytest.fixture
async def database():
    async with init(Entry, Vehicle, Car) as database:
        for tags in ([5, 1], [4, 2], [3, 3], [2, 4], [1, 5]):
            await Entry(
                tags=tags, first=tags[0], items=[Price(price=tags[0])]
            ).insert()
        yield database


async def test_a_cursor_over_a_list_sort_is_refused_with_a_hint(database):
    query = Entry.find().sort("-tags")
    page = await query.paginate(limit=2)
    assert page.next is not None

    with pytest.raises(QueryError) as caught:
        await query.paginate(limit=2, cursor=page.next)

    assert "skip=" in caught.value.beanie_hint


async def test_after_over_a_list_sort_is_refused_with_a_hint(database):
    query = Entry.find().sort("tags")
    page = await query.paginate(limit=2)

    with pytest.raises(QueryError) as caught:
        await query.paginate(limit=2, after=page.items[-1].id)

    assert "skip=" in caught.value.beanie_hint


async def test_skip_over_a_list_sort_gives_every_row_once(database):
    query = Entry.find().sort("-tags")
    seen = []

    for skip in (0, 2, 4):
        page = await query.paginate(limit=2, skip=skip)
        seen += [row.id for row in page.items]

    assert len(seen) == 5
    assert len(set(seen)) == 5


async def test_a_scalar_sort_still_pages_by_cursor(database):
    query = Entry.find().sort("first")

    first = await query.paginate(limit=2)
    second = await query.paginate(limit=2, cursor=first.next)

    assert [row.first for row in second.items] == [3, 4]


async def test_a_sort_path_through_a_list_of_models_is_refused(database):
    query = Entry.find().sort("items.price")
    page = await query.paginate(limit=2)

    with pytest.raises(QueryError) as caught:
        await query.paginate(limit=2, cursor=page.next)

    assert "skip=" in caught.value.beanie_hint


@pytest.mark.parametrize("limit", [2, 10])
async def test_a_projection_without_the_sort_field_fails_before_the_query(
    database, limit
):
    query = Entry.find(projection_model=OnlyId).sort("first")

    with pytest.raises(QueryError):
        await query.paginate(limit=limit)


async def test_a_projection_without_the_sort_field_fails_on_an_empty_set(
    database,
):
    await Entry.find().delete()
    query = Entry.find(projection_model=OnlyId).sort("first")

    with pytest.raises(QueryError):
        await query.paginate(limit=2)


async def test_a_projection_without_the_sort_fields_says_so(database):
    class Bare(BaseModel):
        name: str = ""

    with pytest.raises(QueryError, match="does not have it"):
        await Entry.find().sort("first").project(Bare).paginate(limit=2)


async def test_a_sort_by_a_field_of_a_child_class_works_with_children(
    database,
):
    await Car(doors=2).insert()
    await Car(doors=4).insert()

    page = (
        await Vehicle.find(with_children=True).sort("doors").paginate(limit=1)
    )
    second = await (
        Vehicle.find(with_children=True)
        .sort("doors")
        .paginate(limit=1, cursor=page.next)
    )

    assert [row.doors for row in page.items] == [2]
    assert [row.doors for row in second.items] == [4]
