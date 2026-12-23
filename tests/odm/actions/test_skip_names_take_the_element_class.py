"""`insert_many` and `replace_many` take a name of the class of the element
in `skip_actions`: a name that only the subclass has works for an element of
that subclass, and the hook runs when it is not named."""

import pytest

from beanie import Document
from beanie.actions import Insert, Replace, before_event
from tests.support.database import init

pytestmark = pytest.mark.contract

LOG: list[str] = []


class Vehicle(Document):
    n: int = 0

    class Settings:
        is_root = True


class Car(Vehicle):
    @before_event(Insert, Replace)
    def honk(self):
        LOG.append("honk")


async def rows() -> int:
    return await Vehicle.get_pymongo_collection().count_documents({})


@pytest.fixture
async def ready():
    async with init(Vehicle, Car):
        LOG.clear()
        yield


async def test_insert_many_takes_a_name_of_the_class_of_the_element(ready):
    await Vehicle.insert_many([Car(n=1)], skip_actions=["honk"])
    assert LOG == []
    assert await rows() == 1


async def test_insert_many_runs_the_hook_without_the_skip(ready):
    await Vehicle.insert_many([Car(n=1)])
    assert LOG == ["honk"]


async def test_replace_many_takes_a_name_of_the_class_of_the_element(ready):
    car = await Car(n=1).insert()
    LOG.clear()
    car.n = 2
    await Vehicle.replace_many([car], skip_actions=["honk"])
    assert LOG == []
    assert (await Car.get(car.id)).n == 2
