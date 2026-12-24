"""A field with the name of a method of Document is refused by
init_beanie: the field would stand in the place of the method. The columns of
a View are not checked."""

import warnings

import pytest
from pydantic import ConfigDict, Field

from beanie import Document, View
from beanie.exceptions import InitError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Plain(Document):
    text: str = ""


class Aliased(Document):
    total: int = Field(default=0, alias="count")


def document_with(name: str) -> type[Document]:
    with pytest.warns(UserWarning, match="shadows an attribute"):
        return type(Document)(
            "Counter",
            (Document,),
            {"__annotations__": {name: int}, name: 0, "__module__": __name__},
        )


@pytest.mark.parametrize(
    "name", ["count", "save", "insert", "find", "set", "delete", "aggregate"]
)
async def test_a_field_named_like_a_document_method_is_refused(name):
    model = document_with(name)
    with pytest.raises(InitError) as caught:
        async with init(model):
            pass
    assert f"Counter.{name}" in str(caught.value)
    assert f"{name}()" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert f'Field(alias="{name}")' in caught.value.beanie_hint


class Sale(Document):
    city: str = ""


with warnings.catch_warnings():
    warnings.filterwarnings("ignore", "Field name", UserWarning)

    class SalesByCity(View):
        city: str = Field(alias="_id")
        count: int = 0

        class Settings:
            source = Sale
            pipeline = [{"$group": {"_id": "$city", "count": {"$sum": 1}}}]


async def test_a_group_view_with_a_count_column_still_works():
    async with init(Sale, SalesByCity):
        await Sale(city="a").insert()
        await Sale(city="a").insert()
        [row] = await SalesByCity.find_all().to_list()
        assert (row.city, row.count) == ("a", 2)


@pytest.mark.parametrize(
    "stored, field",
    [
        ("n", Field(default=0, alias="n")),
        ("count", 0),
    ],
)
async def test_the_hint_keeps_the_stored_name(stored, field):
    with pytest.warns(UserWarning, match="shadows an attribute"):
        model = type(Document)(
            "Counter",
            (Document,),
            {
                "__annotations__": {"count": int},
                "count": field,
                "__module__": __name__,
            },
        )
    with pytest.raises(InitError) as caught:
        async with init(model):
            pass
    assert caught.value.beanie_hint is not None
    assert f'Field(alias="{stored}")' in caught.value.beanie_hint


async def test_the_hint_keeps_the_name_of_an_alias_generator():
    with pytest.warns(UserWarning, match="shadows an attribute"):

        class Shouting(Document):
            model_config = ConfigDict(alias_generator=str.upper)

            count: int = 0

    with pytest.raises(InitError) as caught:
        async with init(Shouting):
            pass
    assert caught.value.beanie_hint is not None
    assert 'Field(alias="COUNT")' in caught.value.beanie_hint


async def test_an_alias_that_is_a_method_name_is_accepted():
    async with init(Aliased):
        await Aliased(count=3).insert()
        assert await Aliased.count() == 1
        row = await Aliased.beanie_model.pymongo_collection().find_one()
        assert row is not None
        assert row["count"] == 3
