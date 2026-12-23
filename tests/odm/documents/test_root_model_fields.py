"""A Pydantic `RootModel` used as the type of a field is stored as its root
value, and a change inside the root is saved, also for a root model with its
own `__iter__` (issue 830)."""

import pytest
from pydantic import Field, RootModel

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Pets(RootModel[list[str]]):
    pass


class Kennel(Document):
    pets: Pets


class Numbers(RootModel[list[int]]):
    def __iter__(self):
        return iter(self.root)


class Basket(Document):
    items: Numbers = Field(default_factory=lambda: Numbers([]))


@pytest.fixture
async def database():
    async with init(Kennel, Basket) as database:
        yield database


async def test_a_root_model_is_stored_as_its_root_value(database):
    kennel = Kennel(pets=["dog", "cat", "fish"])
    await kennel.insert()

    loaded = await Kennel.get(kennel.id)
    stored = await Kennel.get_pymongo_collection().find_one({"_id": kennel.id})

    assert loaded.pets.root == ["dog", "cat", "fish"]
    assert stored["pets"] == ["dog", "cat", "fish"]


async def test_save_with_a_root_model_that_has_its_own_iter(database):
    basket = await Basket(items=[1, 2, 3]).insert()
    basket.items.root.append(4)
    await basket.save()

    reloaded = await Basket.get(basket.id)

    assert reloaded.items.root == [1, 2, 3, 4]
