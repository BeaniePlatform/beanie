"""The indexes of a class family (docs/odm/indexes.md "Indexes of a class
family"): the indexes of all the members belong to the collection, the order of
`document_models` does not change the result, and dropping keeps what any
member declares."""

from typing import Annotated

import pytest

from beanie import Document
from beanie.fields import Indexed
from tests.support.database import init, init_on, scratch_database
from tests.support.indexes import (
    CREATE,
    IndexCommandLog,
    index_names,
    index_state,
)

pytestmark = pytest.mark.feature


class Vehicle(Document):
    color: Annotated[str, Indexed()] = ""

    class Settings:
        is_root = True


class Car(Vehicle):
    plate: Annotated[str, Indexed()] = ""


class Bicycle(Vehicle):
    frame: Annotated[str, Indexed()] = ""


class Shapes(Document):
    class Settings:
        is_root = True


class Circle(Shapes):
    radius: Annotated[int, Indexed()] = 0


class Square(Shapes):
    side: Annotated[int, Indexed()] = 0


async def test_the_indexes_of_every_member_in_the_call_belong_to_the_collection():
    async with init(Vehicle, Car) as thrown:
        first = await index_names(thrown.database["Vehicle"])

        await init_on(thrown.database, Bicycle, allow_index_dropping=True)
        second = await index_names(thrown.database["Vehicle"])

    assert first == ["color_1", "plate_1"]
    assert second == ["color_1", "frame_1", "plate_1"]


async def test_dropping_keeps_the_indexes_that_any_member_declares():
    async with scratch_database("family") as database:
        await database["Vehicle"].create_index("old", name="old_1")

        await init_on(
            database, Vehicle, Car, Bicycle, allow_index_dropping=True
        )
        names = await index_names(database["Vehicle"])

    assert names == ["color_1", "frame_1", "plate_1"]


@pytest.mark.parametrize(
    "order",
    [(0, 1, 2), (2, 1, 0), (1, 0, 2)],
    ids=["root first", "root last", "root second"],
)
async def test_the_order_of_the_models_does_not_change_the_result(order):
    members = (Shapes, Circle, Square)
    async with scratch_database("family") as database:
        await database["Shapes"].create_index("old", name="old_1")

        await init_on(
            database,
            *[members[place] for place in order],
            allow_index_dropping=True,
        )
        names = await index_names(database["Shapes"])

    assert names == ["radius_1", "side_1"]


async def test_an_index_that_a_child_inherits_is_made_once():
    log = IndexCommandLog()
    async with scratch_database("family", listeners=[log]) as database:
        await init_on(database, Vehicle, Car, Bicycle)
        state = await index_state(database["Vehicle"])

    made = [
        name
        for command, names in log.commands
        if command == CREATE
        for name in names
    ]
    assert sorted(made) == ["color_1", "frame_1", "plate_1"]
    assert sorted(state) == ["_id_", "color_1", "frame_1", "plate_1"]
