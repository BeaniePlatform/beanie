"""`insert_many` and `replace_many` run the hooks of the class of each element,
so a name in `skip_actions` is checked against the class of the element: a
name that only the subclass has works for an element of that subclass, and a
name that the element's class does not have is a `QueryError` that names the
class of the element (not the class the method is called on), before anything
is written."""

import pytest

from beanie import Document
from beanie.actions import Insert, Replace, before_event
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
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

    @before_event(Insert, Replace)
    def toot(self):
        LOG.append("toot")


class Bicycle(Vehicle):
    @before_event(Insert, Replace)
    def ring(self):
        LOG.append("ring")


async def rows() -> int:
    return await Vehicle.get_pymongo_collection().count_documents({})


def refusal(name: str, class_name: str) -> str:
    return (
        f"skip_actions names {name!r}, which is neither a direction nor a "
        f"hook of {class_name}"
    )


@pytest.fixture
async def ready():
    async with init(Vehicle, Car, Bicycle):
        LOG.clear()
        yield


async def test_insert_many_refuses_a_name_the_class_of_the_element_lacks(
    ready,
):
    with pytest.raises(QueryError) as caught:
        await Vehicle.insert_many([Car(n=1)], skip_actions=["ring"])
    assert str(caught.value) == refusal("ring", "Car")
    assert caught.value.beanie_hint == (
        "Pass Before, After or the name of a hook of Car: honk, toot."
    )
    assert LOG == []
    assert await rows() == 0


async def test_insert_many_refuses_the_list_when_one_element_lacks_the_name(
    ready,
):
    with pytest.raises(QueryError) as caught:
        await Vehicle.insert_many(
            [Car(n=1), Bicycle(n=2)], skip_actions=["honk"]
        )
    assert str(caught.value) == refusal("honk", "Bicycle")
    assert caught.value.beanie_hint == (
        "Pass Before, After or the name of a hook of Bicycle: ring."
    )
    assert LOG == []
    assert await rows() == 0


async def test_replace_many_refuses_a_name_the_class_of_the_element_lacks(
    ready,
):
    car = await Car(n=1).insert()
    LOG.clear()
    car.n = 2
    with pytest.raises(QueryError) as caught:
        await Vehicle.replace_many([car], skip_actions=["ring"])
    assert str(caught.value) == refusal("ring", "Car")
    assert caught.value.beanie_hint == (
        "Pass Before, After or the name of a hook of Car: honk, toot."
    )
    assert LOG == []
    assert (await Car.get(car.id)).n == 1


async def test_replace_many_refuses_the_list_when_one_element_lacks_the_name(
    ready,
):
    car = await Car(n=1).insert()
    bicycle = await Bicycle(n=1).insert()
    LOG.clear()
    car.n = 2
    bicycle.n = 2
    with pytest.raises(QueryError) as caught:
        await Vehicle.replace_many([car, bicycle], skip_actions=["honk"])
    assert str(caught.value) == refusal("honk", "Bicycle")
    # the hook of the first element did not run, nothing was written
    assert LOG == []
    assert (await Car.get(car.id)).n == 1
    assert (await Bicycle.get(bicycle.id)).n == 1


async def test_replace_many_with_a_writer_queues_nothing_when_one_lacks_the_name(
    ready,
):
    car = await Car(n=1).insert()
    bicycle = await Bicycle(n=1).insert()
    LOG.clear()
    car.n = 2
    bicycle.n = 2
    async with BulkWriter() as writer:
        with pytest.raises(QueryError) as caught:
            await Vehicle.replace_many(
                [car, bicycle], skip_actions=["honk"], bulk_writer=writer
            )
        assert str(caught.value) == refusal("honk", "Bicycle")
        assert LOG == []
        assert len(writer.operations) == 0
    assert (await Car.get(car.id)).n == 1
