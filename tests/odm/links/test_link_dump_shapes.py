"""The dump of documents with links built in memory (docs "Writing links in a
dump"): an unfetched link is a `DBRef` in python mode and `{"$ref", "$id"}` in
JSON mode, `None` stays `None`, a document that is already being written above
is written as that reference (a cycle is cut, no error, an unsaved document
gets a null id), the same document in two places is written whole twice, and
two dumps share nothing, also in threads and tasks."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from bson import DBRef, ObjectId
from pydantic import BaseModel, Field

from beanie import Document
from beanie.fields import BackLink, Link
from tests.support.database import init

pytestmark = pytest.mark.contract


class Garage(Document):
    place: str = ""


class Owner(Document):
    name: str = ""
    cars: list[BackLink["Car"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )


class Car(Document):
    plate: str = ""
    owner: Link[Owner] | None = None
    garage: Link[Garage] | None = None


@pytest.fixture
async def database():
    async with init(Garage, Owner, Car) as database:
        yield database


# -------------------------------------------------- documents in memory


def test_dump_rows(database):
    ident = ObjectId()
    owner = Owner(id=ident, name="b")
    car = Car(plate="p")
    assert car.model_dump(mode="json")["owner"] is None
    car.owner = Link(owner.to_ref(), Owner)
    expected = {"$ref": "Owner", "$id": str(ident)}
    assert car.model_dump(mode="json")["owner"] == expected
    assert json.loads(car.model_dump_json())["owner"] == expected
    assert car.model_dump()["owner"] == DBRef("Owner", ident)
    car.owner = owner
    dumped = car.model_dump(mode="json")
    assert dumped["owner"]["name"] == "b"
    assert dumped["owner"]["id"] == str(ident)


def test_dump_and_load_give_the_same_kind_of_objects(database):
    ident = ObjectId()
    owner = Owner(id=ident, name="b")
    car = Car(plate="p", owner=Link(owner.to_ref(), Owner))
    loaded = Car.model_validate_json(car.model_dump_json())
    assert type(loaded.owner) is Link
    assert loaded.owner.ref == DBRef("Owner", ident)
    with_document = Car(plate="p", owner=owner)
    loaded = Car.model_validate_json(with_document.model_dump_json())
    assert isinstance(loaded.owner, Owner)
    assert loaded.owner.name == "b"


def test_a_dump_in_the_database_shape_loads_back_as_unfetched_links(database):
    owner = Owner(id=ObjectId(), name="b", cars=[Car(id=ObjectId())])
    car = Car(plate="p", owner=Link(owner.to_ref(), Owner))
    loaded = Car.model_validate_json(car.model_dump_json())
    assert type(loaded.owner) is Link
    assert loaded.owner.ref == owner.to_ref()
    loaded_owner = Owner.model_validate_json(owner.model_dump_json())
    assert loaded_owner.id == owner.id


def test_dump_backlink_rows(database):
    owner = Owner(name="b", cars=[BackLink(Car)])
    assert owner.model_dump(mode="json")["cars"] == [{"collection": "Car"}]
    assert isinstance(owner.model_dump()["cars"][0], BackLink)
    owner.cars = [Car(plate="p")]
    assert owner.model_dump(mode="json")["cars"][0]["plate"] == "p"


def test_dump_cycle_stops_with_a_reference(database):
    owner = Owner(id=ObjectId(), name="b")
    car = Car(id=ObjectId(), plate="p", owner=owner)
    owner.cars = [car]
    dumped = owner.model_dump(mode="json")
    inner = dumped["cars"][0]
    assert inner["plate"] == "p"
    assert inner["owner"] == {"$ref": "Owner", "$id": str(owner.id)}
    assert json.dumps(dumped)
    again = car.model_dump(mode="json")
    assert again["owner"]["cars"][0] == {"$ref": "Car", "$id": str(car.id)}


def test_the_same_document_in_two_places_is_expanded_twice(database):
    garage = Garage(id=ObjectId(), place="north")
    owner = Owner(
        id=ObjectId(),
        cars=[
            Car(id=ObjectId(), plate="1", garage=garage),
            Car(id=ObjectId(), plate="2", garage=garage),
        ],
    )
    dumped = owner.model_dump(mode="json")
    assert [car["garage"]["place"] for car in dumped["cars"]] == [
        "north",
        "north",
    ]


def test_a_cycle_of_documents_without_ids_ends_with_a_null_id_reference(
    database,
):
    owner = Owner(name="b")
    car = Car(plate="p", owner=owner)
    owner.cars = [car]
    dumped = owner.model_dump(mode="json")
    assert dumped["cars"][0]["plate"] == "p"
    assert dumped["cars"][0]["owner"] == {"$ref": "Owner", "$id": None}


def test_two_different_unsaved_documents_of_one_class_are_both_written(
    database,
):
    # car1.owner = o1, o1.cars = [car2], car2.owner = o3 (another unsaved
    # owner): o3 is written whole
    first_owner = Owner(name="o1")
    other_owner = Owner(name="o3")
    second_car = Car(plate="2", owner=other_owner)
    first_owner.cars = [second_car]
    first_car = Car(plate="1", owner=first_owner)
    dumped = first_car.model_dump(mode="json")
    inner_car = dumped["owner"]["cars"][0]
    assert inner_car["plate"] == "2"
    assert inner_car["owner"]["name"] == "o3"
    assert "id" in inner_car["owner"]


def test_a_saved_document_is_a_reference_with_its_id_as_text(database):
    owner = Owner(id=ObjectId(), name="b")
    car = Car(id=ObjectId(), plate="p", owner=owner)
    owner.cars = [car]
    dumped = owner.model_dump(mode="json")
    assert dumped["cars"][0]["owner"] == {
        "$ref": "Owner",
        "$id": str(owner.id),
    }


def test_other_context_keys_are_left_alone(database):
    owner = Owner(id=ObjectId())
    car = Car(plate="p", owner=owner)
    dumped = car.model_dump(mode="json", context={"other": 5})
    assert dumped["owner"]["id"] == str(owner.id)


def test_a_dump_leaves_nothing_behind_for_the_next_dump(database):
    owner = Owner(id=ObjectId(), name="b")
    car = Car(id=ObjectId(), plate="p", owner=owner)
    owner.cars = [car]
    first = car.model_dump(mode="json")
    # the old context key is not read any more, a wrong value changes nothing
    wrong = car.model_dump(mode="json", context={"beanie_links": 1})
    second = car.model_dump(mode="json")
    assert first == wrong == second
    assert second["owner"]["name"] == "b"


def test_dumps_in_threads_never_mix(database):
    def build(index):
        owner = Owner(id=ObjectId(), name=f"b{index}")
        car = Car(id=ObjectId(), plate=f"p{index}", owner=owner)
        owner.cars = [car]
        return owner

    owners = [build(index) for index in range(16)]
    barrier = threading.Barrier(8)

    def run(owner):
        barrier.wait()
        for _ in range(50):
            dumped = owner.model_dump(mode="json")
            assert dumped["cars"][0]["owner"]["$id"] == str(owner.id)
            assert dumped["cars"][0]["plate"] == f"p{owner.name[1:]}"
        return True

    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(run, owners[:8]))


async def test_dumps_in_tasks_never_mix(database):
    async def run(index):
        owner = Owner(id=ObjectId(), name=f"b{index}")
        car = Car(id=ObjectId(), plate=f"p{index}", owner=owner)
        owner.cars = [car]
        await asyncio.sleep(0)
        dumped = owner.model_dump(mode="json")
        await asyncio.sleep(0)
        return dumped["cars"][0]["owner"] == {
            "$ref": "Owner",
            "$id": str(owner.id),
        }

    assert all(await asyncio.gather(*(run(i) for i in range(20))))


@pytest.mark.parametrize("context", [None, {"beanie_links": "refs"}])
def test_none_stays_none_in_every_context(database, context):
    class OptionalLinks(BaseModel):
        link: Link[Garage] | None = None
        back: BackLink[Car] | None = None

    class RequiredLink(BaseModel):
        link: Link[Garage]

    assert OptionalLinks().model_dump(mode="json", context=context) == {
        "link": None,
        "back": None,
    }
    built = RequiredLink.model_construct(link=None)
    assert built.model_dump(mode="json", context=context) == {"link": None}
