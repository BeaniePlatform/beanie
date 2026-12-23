"""docs/odm/init.md "Choose the models" and "Views": what `init_beanie` does
with the list of models (the order of the result) and which wrong argument it
reports first."""

import pytest

from beanie import Document, View, init_beanie
from beanie.exceptions import InitError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Cat(Document):
    name: str = ""

    class Settings:
        indexes = [[("name", 1)]]


class Dog(Document):
    age: int = 0


class Shape(Document):
    class Settings:
        is_root = True


class Circle(Shape):
    radius: float = 0


class CatNameView(View):
    name: str = ""

    class Settings:
        source = Cat
        pipeline = [{"$match": {"name": "Tom"}}]


class NotAModel:
    pass


@pytest.fixture
async def database():
    async with scratch_database("arguments") as database:
        yield database


async def test_the_models_of_the_result_are_documents_first_in_the_given_order(
    database,
):
    result = await init_beanie(
        database=database,
        document_models=[CatNameView, Dog, Cat, Circle, Shape],
    )

    assert result.document_models == [Dog, Cat, Circle, Shape, CatNameView]
    await result.close()


async def test_the_missing_database_is_reported_before_the_model_path():
    with pytest.raises(InitError) as caught:
        await init_beanie(document_models=["no_such.Thing"])

    assert str(caught.value) == (
        "give either database or connection_string to init_beanie, "
        "not none and not both"
    )
    assert caught.value.beanie_hint == (
        "Pass database=... or connection_string=..., one of them."
    )
