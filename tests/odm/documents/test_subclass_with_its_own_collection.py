"""An instance of a subclass that has its own collection (no `is_root`) is not
accepted by the write calls of the parent class: `insert_one`, `insert_many`
and `replace_many` refuse it with a `QueryError` that names the class, and
write nothing. The subclass writes into its own collection through its own
calls. In a family with `is_root = True` the root collection is the right
place for the child."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError, ReplaceError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str = ""


class Part(Product):
    weight: int = 0


class SubPart(Part):
    batch: int = 0


class Vehicle(Document):
    name: str = ""

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int = 4


@pytest.fixture
async def database():
    async with init(Product, Part, SubPart, Vehicle, Car) as database:
        yield database


async def count(model):
    return await model.get_pymongo_collection().count_documents({})


async def test_insert_one_through_the_parent_refuses_a_subclass_instance(
    database,
):
    with pytest.raises(QueryError) as caught:
        await Product.insert_one(Part(name="p"))

    assert str(caught.value) == (
        "Product.insert_one takes an instance of Product, got Part"
    )
    assert caught.value.beanie_code == "query"
    hint = caught.value.beanie_hint
    assert "Part" in hint
    assert "Part.insert_one(...)" in hint
    assert "is_root = True" in hint
    assert "Model.insert_one(Model(name='x'))" in hint
    assert await count(Product) == 0
    assert await count(Part) == 0


async def test_insert_many_through_the_parent_refuses_a_subclass_instance(
    database,
):
    with pytest.raises(QueryError) as caught:
        await Product.insert_many([Product(name="ok"), Part(name="p")])

    assert str(caught.value) == (
        "element 1 of the documents is Part, expected Product"
    )
    assert caught.value.beanie_code == "query"
    hint = caught.value.beanie_hint
    assert "Part.insert_many(...)" in hint
    assert "is_root = True" in hint
    assert await count(Product) == 0
    assert await count(Part) == 0


async def test_insert_many_of_a_generator_refuses_a_subclass_instance(
    database,
):
    with pytest.raises(QueryError) as caught:
        await Product.insert_many(
            Part(name=str(number)) for number in range(2)
        )

    assert str(caught.value) == (
        "element 0 of the documents is Part, expected Product"
    )
    assert await count(Product) == 0
    assert await count(Part) == 0


async def test_insert_many_refuses_a_grandchild_that_has_its_own_collection(
    database,
):
    with pytest.raises(QueryError) as caught:
        await Product.insert_many([SubPart(name="s")])

    assert str(caught.value) == (
        "element 0 of the documents is SubPart, expected Product"
    )
    assert "SubPart.insert_many(...)" in caught.value.beanie_hint
    assert await count(SubPart) == 0
    assert await count(Product) == 0


async def test_replace_many_through_the_parent_refuses_a_subclass_instance(
    database,
):
    part = await Part(name="p").insert()
    part.name = "changed"

    with pytest.raises(QueryError) as caught:
        await Product.replace_many([part])

    assert not isinstance(caught.value, ReplaceError)
    assert str(caught.value) == (
        "Product.replace_many: the element at position 0 is Part, "
        "an instance of Product was expected"
    )
    assert caught.value.beanie_code == "query"
    hint = caught.value.beanie_hint
    assert "Part.replace_many(...)" in hint
    assert "is_root = True" in hint
    stored = await Part.get_pymongo_collection().find_one({"_id": part.id})
    assert stored["name"] == "p"


async def test_the_subclass_writes_into_its_own_collection(database):
    await Part(name="one").insert()
    await Part.insert_one(Part(name="two"))
    await Part.insert_many([Part(name="three")])

    assert await count(Part) == 3
    assert await count(Product) == 0


async def test_a_child_of_a_root_goes_into_the_root_collection(database):
    await Vehicle.insert_one(Car(name="one"))
    await Vehicle.insert_many([Car(name="two")])

    rows = await Vehicle.get_pymongo_collection().find({}).to_list()
    assert sorted(row["name"] for row in rows) == ["one", "two"]
    assert await count(Car) == await count(Vehicle)


async def test_replace_many_of_a_child_of_a_root_replaces_in_the_root(
    database,
):
    car = await Car(name="old").insert()
    car.name = "new"

    await Vehicle.replace_many([car])

    stored = await Vehicle.get_pymongo_collection().find_one({"_id": car.id})
    assert stored["name"] == "new"


async def test_a_child_of_a_root_that_is_not_set_up_is_refused_with_a_hint():
    async with init(Vehicle):
        with pytest.raises(QueryError) as caught:
            await Vehicle.insert_one(Car(name="x"))

    assert "document_models of init_beanie" in caught.value.beanie_hint
    assert "Car" in caught.value.beanie_hint
