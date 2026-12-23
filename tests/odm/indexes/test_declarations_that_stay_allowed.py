"""Index declarations that look like the refused ones of
`test_contract_index_refusals.py` and stay allowed (docs/odm/indexes.md):
an embedded model, a dataclass or a `TypedDict` without a mark (also a
dataclass that holds itself, a `ClassVar` that is no field, a link inside a
dataclass), a link to a document with its own marks, one name in a parent and
in its child, a model that holds itself, a document inside an embedded model,
and the replacement of an index that stands in the way when dropping is on."""

import dataclasses
from typing import Annotated, ClassVar

import pytest
from pydantic import BaseModel
from pydantic.dataclasses import dataclass
from pymongo import IndexModel
from typing_extensions import TypedDict

from beanie import Document
from beanie.fields import Indexed, Link
from tests.support.database import init, init_on, scratch_database
from tests.support.indexes import index_names

pytestmark = pytest.mark.feature


class Place(BaseModel):
    city: str = ""


class Shop(Document):
    name: Annotated[str, Indexed()] = ""


class Order(Document):
    place: Place = Place()
    shop: Link[Shop] | None = None
    note: Annotated[str, Indexed()] = ""

    class Settings:
        indexes = [IndexModel([("place.city", 1)], name="by_city")]


@dataclass
class Spot:
    city: str = ""


class Mark(TypedDict):
    city: str


class Outlet(Document):
    spot: Spot = Spot()
    spots: list[Spot] = []
    marks: dict[str, Mark] = {}
    note: Annotated[str, Indexed()] = ""

    class Settings:
        indexes = [IndexModel([("spot.city", 1)], name="by_city")]


@dataclasses.dataclass
class Kiosk:
    city: str = ""


class Market(Document):
    kiosk: Kiosk = Kiosk()


@dataclasses.dataclass
class Stand:
    kind: ClassVar[Annotated[str, Indexed()]] = "stand"
    city: str = ""


class Fair(Document):
    stand: Stand = Stand()


@dataclasses.dataclass
class Node:
    label: str = ""
    next: "Node | None" = None


class Trail(Document):
    start: Node = Node()


@dataclasses.dataclass
class Booth:
    owner: Link[Shop] | None = None


class Pavilion(Document):
    booth: Booth | None = None


class Chain(BaseModel):
    label: str = ""
    next: "Chain | None" = None


class Route(Document):
    start: Chain = Chain()
    stops: list[Chain] = []


class Box(Document):
    code: Annotated[str, Indexed()] = ""


class Crate(BaseModel):
    box: Box | None = None


class Truck(Document):
    crate: Crate = Crate()


class Warehouse(Document):
    code: Annotated[str, Indexed(unique=True)]


class Station(Document):
    code: str = ""

    class Settings:
        indexes = [IndexModel([("code", 1)], name="same", unique=True)]


class Depot(Station):
    class Settings:
        merge_indexes = True
        indexes = [IndexModel([("code", 1)], name="same", unique=True)]


async def test_an_embedded_model_without_a_mark_and_a_link_are_no_problem():
    async with init(Order, Shop) as thrown:
        orders = await index_names(thrown.database["Order"])
        shops = await index_names(thrown.database["Shop"])

    assert orders == ["by_city", "note_1"]
    assert shops == ["name_1"]


async def test_a_dataclass_and_a_typed_dict_without_a_mark_are_no_problem():
    async with init(Outlet) as thrown:
        names = await index_names(thrown.database["Outlet"])

    assert names == ["by_city", "note_1"]


async def test_a_stdlib_dataclass_without_a_mark_is_no_problem():
    async with init(Market) as thrown:
        names = await index_names(thrown.database["Market"])

    assert names == []


async def test_a_class_variable_with_a_mark_is_no_field_of_the_dataclass():
    async with init(Fair) as thrown:
        names = await index_names(thrown.database["Fair"])

    assert names == []


async def test_a_dataclass_that_holds_itself_is_looked_into_once():
    async with init(Trail) as thrown:
        names = await index_names(thrown.database["Trail"])

    assert names == []


async def test_a_link_inside_a_dataclass_is_not_a_target_to_list():
    async with init(Pavilion) as thrown:
        names = await index_names(thrown.database["Pavilion"])

    assert names == []


async def test_a_model_that_holds_itself_is_looked_into_once():
    async with init(Route) as thrown:
        names = await index_names(thrown.database["Route"])

    assert names == []


async def test_a_document_inside_an_embedded_model_is_another_collection():
    async with init(Truck, Box) as thrown:
        names = await index_names(thrown.database["Truck"])

    assert names == []


async def test_the_same_name_in_a_parent_and_in_its_child_is_one_index():
    async with init(Depot) as thrown:
        names = await index_names(thrown.database["Depot"])

    assert names == ["same"]


async def test_dropping_replaces_the_index_that_was_in_the_way():
    async with scratch_database("replace") as database:
        await database["Warehouse"].create_index(
            "code", name="by_hand", unique=True
        )

        await init_on(database, Warehouse, allow_index_dropping=True)

        names = await index_names(database["Warehouse"])

    assert names == ["code_1"]
