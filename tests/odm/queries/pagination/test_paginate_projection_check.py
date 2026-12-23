"""A projection model that leaves out a field that `paginate()` orders by is
refused before any command is sent, in every mode and also with no sort (the
id is the last sort key; docs/odm/pagination.md, "With a projection"). A real
driver listener sees the commands."""

import pytest
from bson import ObjectId
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import PydanticObjectId
from tests.support.commands import CommandLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Item(Document):
    name: str
    price: float


class WithoutId(BaseModel):
    name: str
    price: float


class WithId(BaseModel):
    id: PydanticObjectId = Field(alias="_id")
    name: str
    price: float


@pytest.fixture
async def sent():
    log = CommandLog()
    async with scratch_database(
        "page_projection", listeners=[log]
    ) as database:
        await init_on(database, Item)
        for name, price in (("tea", 3.5), ("milk", 4.0), ("rice", 1.0)):
            await Item(name=name, price=price).insert()
        log.clear()
        yield log


@pytest.mark.parametrize("sort", [None, "price", ("price", "name")])
@pytest.mark.parametrize("mode", ["skip", "after", "count"])
async def test_a_projection_without_the_id_is_refused_before_any_command(
    sent, sort, mode
):
    query = Item.find().project(WithoutId)
    if sort is not None:
        query = (
            query.sort(*sort) if isinstance(sort, tuple) else query.sort(sort)
        )
    options = {
        "skip": {"skip": 0},
        "after": {"after": ObjectId()},
        "count": {"count": True},
    }[mode]

    with pytest.raises(QueryError) as caught:
        await query.paginate(limit=2, **options)

    assert "'_id'" in str(caught.value)
    assert "does not have it" in str(caught.value)
    assert "sort field" in caught.value.beanie_hint
    assert sent.names == []


async def test_a_projection_without_the_sort_field_is_still_refused_first(
    sent,
):
    with pytest.raises(QueryError, match="'price'"):
        await Item.find().sort("price").project(Weightless).paginate(limit=2)

    assert sent.names == []


class Weightless(BaseModel):
    id: PydanticObjectId = Field(alias="_id")
    name: str


async def test_a_projection_with_the_id_pages_with_no_sort(sent):
    page = await Item.find().project(WithId).paginate(limit=2)

    assert [item.name for item in page.items] == ["tea", "milk"]
    assert page.has_more is True
