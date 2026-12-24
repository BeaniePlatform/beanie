"""docs/odm/relations.md: the examples of the page, with the results that the
page promises."""

import json

import pytest
from bson import DBRef, ObjectId
from pydantic import Field, ValidationError

from beanie import Document
from beanie.exceptions import DocumentNotSavedError, StoredDataError
from beanie.fields import BackLink, DeleteRules, Link, WriteRules


class RpLock(Document):
    key: str

    class Settings:
        name = "doc_rp_lock"


class RpDoor(Document):
    height: int = 200
    lock: Link[RpLock] | None = None

    class Settings:
        name = "doc_rp_door"


class RpWindow(Document):
    x: int

    class Settings:
        name = "doc_rp_window"


class RpHouse(Document):
    name: str
    door: Link[RpDoor]
    windows: list[Link[RpWindow]] = []

    class Settings:
        name = "doc_rp_house"


class RpHome(Document):
    address: str
    residents: list[BackLink["RpPerson"]] = Field(
        json_schema_extra={"original_field": "home"}
    )

    class Settings:
        name = "doc_rp_home"


class RpPerson(Document):
    name: str
    home: Link[RpHome]

    class Settings:
        name = "doc_rp_person"


@pytest.fixture
async def world(fresh):
    return await fresh(RpLock, RpDoor, RpWindow, RpHouse, RpHome, RpPerson)


async def make_house():
    house = RpHouse(
        name="Oak street 1",
        door=RpDoor(height=210, lock=RpLock(key="k1")),
        windows=[RpWindow(x=1), RpWindow(x=2)],
    )
    await house.insert(link_rule=WriteRules.WRITE)
    return house


async def test_a_link_to_a_document_without_an_id_is_refused(world):
    with pytest.raises(DocumentNotSavedError):
        await RpHouse(name="n", door=RpDoor()).insert()


async def test_write_saves_the_targets_and_the_nested_links(world):
    house = await make_house()
    assert await RpDoor.count() == 1
    assert await RpLock.count() == 1
    assert await RpWindow.count() == 2
    assert house.id is not None


async def test_do_nothing_writes_only_the_document(world):
    house = await make_house()
    loaded = await RpHouse.get(house.id, fetch_links=True)
    loaded.door.height = 999
    await loaded.save()
    assert (await RpDoor.get(loaded.door.id)).height == 210
    await loaded.save(link_rule=WriteRules.WRITE)
    assert (await RpDoor.get(loaded.door.id)).height == 999


async def test_an_insert_leaves_a_stored_linked_document(world):
    door = await RpDoor(height=200).insert()
    forged = RpDoor.model_validate({"_id": door.id, "height": 1})
    await RpHouse(name="n", door=forged).insert(link_rule=WriteRules.WRITE)
    assert (await RpDoor.get(door.id)).height == 200
    assert await RpDoor.count() == 1


async def test_an_insert_does_not_move_a_stored_back_linked_document(world):
    old = await RpHome(address="a").insert()
    person = await RpPerson(name="Ann", home=old).insert()
    new = RpHome(address="b", residents=[person])
    await new.insert(link_rule=WriteRules.WRITE)
    assert (await RpPerson.get(person.id)).home.ref.id == old.id
    person.home = new
    await person.save()
    assert (await RpPerson.get(person.id)).home.ref.id == new.id


async def test_reading_links_gives_link_objects_until_fetched(world):
    house = await make_house()
    plain = await RpHouse.get(house.id)
    assert type(plain.door) is Link
    loaded = await RpHouse.get(house.id, fetch_links=True)
    assert loaded.door.height == 210
    assert loaded.door.lock.key == "k1"
    assert [window.x for window in loaded.windows] == [1, 2]


async def test_a_missing_target_keeps_its_link(world):
    house = await make_house()
    door = await RpDoor.get(house.door.id)
    await door.delete()
    loaded = await RpHouse.get(house.id, fetch_links=True)
    assert type(loaded.door) is Link


async def test_how_deep_to_load(world):
    house = await make_house()
    shallow = await RpHouse.get(house.id, fetch_links=True, nesting_depth=1)
    assert shallow.door.height == 210
    assert type(shallow.door.lock) is Link
    per_field = await RpHouse.find(
        fetch_links=True, nesting_depths_per_field={"door": 1}
    ).to_list()
    assert type(per_field[0].door.lock) is Link


async def test_the_order_of_a_list_of_links(world):
    windows = [await RpWindow(x=n).insert() for n in (3, 1, 2)]
    house = await RpHouse(
        name="h", door=await RpDoor().insert(), windows=windows
    ).insert()
    await windows[1].delete()
    loaded = await RpHouse.get(house.id, fetch_links=True)
    assert [type(item) for item in loaded.windows] == [
        RpWindow,
        Link,
        RpWindow,
    ]
    assert loaded.windows[0].x == 3
    assert loaded.windows[2].x == 2


async def test_fetch_link_fetch_all_links_and_fetch(world):
    house = await make_house()
    one = await RpHouse.get(house.id)
    await one.fetch_link(RpHouse.door)
    assert one.door.height == 210
    assert type(one.windows[0]) is Link
    await one.fetch_all_links()
    assert one.windows[0].x == 1
    again = await RpHouse.get(house.id)
    door = await again.door.fetch()
    assert door.height == 210
    same = await Link.fetch_one(again.door)
    assert same.id == door.id


async def test_fetch_many_and_fetch_list_keep_order_and_missing_links(world):
    house = await make_house()
    plain = await RpHouse.get(house.id)
    gone = await RpWindow(x=9).insert()
    gone_link = Link(DBRef("doc_rp_window", gone.id), RpWindow)
    await gone.delete()
    result = await Link.fetch_many(
        [plain.windows[1], gone_link, plain.windows[0], plain.windows[1]]
    )
    assert [type(item) for item in result] == [
        RpWindow,
        Link,
        RpWindow,
        RpWindow,
    ]
    assert [result[0].x, result[2].x, result[3].x] == [2, 1, 2]
    assert result[0] == result[3]
    assert result[0] is not result[3]
    door = await RpDoor.get(plain.door.ref.id)
    items = await Link.fetch_list([plain.door, door, plain.windows[0]])
    assert [type(item) for item in items] == [RpDoor, RpDoor, RpWindow]


async def test_the_collection_of_a_reference_is_checked(world):
    home = await RpHome(address="a").insert()
    fine = RpPerson(
        name="p", home={"id": home.id, "collection": "doc_rp_home"}
    )
    assert fine.home.ref.id == home.id
    with pytest.raises(ValidationError):
        RpPerson(name="p", home={"id": home.id, "collection": "Houses"})
    with pytest.raises(ValidationError):
        RpHouse(name="n", door=None)


async def test_a_bad_stored_reference_is_rewritten_by_an_update(world):
    home = await RpHome(address="a").insert()
    person = await RpPerson(name="p", home=home).insert()
    collection = RpPerson.get_pymongo_collection()
    await collection.update_one(
        {"_id": person.id}, {"$set": {"home.$ref": "Houses"}}
    )
    with pytest.raises(StoredDataError):
        await RpPerson.get(person.id)
    await collection.update_many(
        {"home.$ref": "Houses"},
        [
            {
                "$set": {
                    "home": {
                        "$setField": {
                            "field": {"$literal": "$ref"},
                            "input": "$home",
                            "value": "doc_rp_home",
                        }
                    }
                }
            }
        ],
    )
    assert (await RpPerson.get(person.id)).name == "p"


async def test_links_in_json_in_the_database_shape(world):
    house = await make_house()
    loaded = await RpHouse.get(house.id, fetch_links=True, nesting_depth=2)
    data = json.loads(loaded.model_dump_json())
    assert data["door"]["height"] == 210
    assert data["door"]["lock"]["key"] == "k1"
    light_house = await RpHouse.get(house.id)
    light = light_house.model_dump(mode="json")
    assert light["door"] == {
        "$ref": "doc_rp_door",
        "$id": str(light_house.door.ref.id),
    }
    assert [w["$ref"] for w in light["windows"]] == ["doc_rp_window"] * 2
    assert light_house.model_dump()["door"] == light_house.door.ref


async def test_a_dump_of_unfetched_links_loads_back_as_unfetched_links(world):
    house = await make_house()
    loaded = await RpHouse.get(house.id)
    light = loaded.model_dump(mode="json")
    back = RpHouse.model_validate(light)
    assert type(back.door) is Link
    assert all(type(window) is Link for window in back.windows)


async def test_filter_by_a_linked_field_needs_fetch_links(world):
    await make_house()
    tall = await RpHouse.find(
        RpHouse.door.height > 205, fetch_links=True
    ).to_list()
    assert [house.name for house in tall] == ["Oak street 1"]
    short = await RpHouse.find(
        RpHouse.door.height > 300, fetch_links=True
    ).to_list()
    assert short == []


async def test_back_links(world):
    home = await RpHome(address="a").insert()
    await RpPerson(name="Ann", home=home).insert()
    await RpPerson(name="Bob", home=home).insert()
    plain = await RpHome.get(home.id)
    assert len(plain.residents) == 1
    assert type(plain.residents[0]) is BackLink
    loaded = await RpHome.get(home.id, fetch_links=True)
    assert sorted(person.name for person in loaded.residents) == ["Ann", "Bob"]
    empty = await RpHome(address="b").insert()
    assert (await RpHome.get(empty.id, fetch_links=True)).residents == []


async def test_save_never_writes_the_back_link_placeholder(world):
    home = await RpHome(address="a").insert()
    await RpPerson(name="Ann", home=home).insert()
    plain = await RpHome.get(home.id)
    plain.address = "changed"
    await plain.save()
    stored = await RpHome.get_pymongo_collection().find_one({"_id": home.id})
    assert "residents" not in stored
    assert stored["address"] == "changed"


async def test_fetch_link_on_an_unsaved_document_fetches_nothing(world):
    home = RpHome(address="a")
    before = list(home.residents)
    await home.fetch_link(RpHome.residents)
    assert home.residents == before
    assert home.id is None


async def test_delete_links_removes_the_linked_documents(world):
    house = await make_house()
    loaded = await RpHouse.get(house.id, fetch_links=True)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert await RpHouse.count() == 0
    assert await RpDoor.count() == 0
    assert await RpLock.count() == 0
    assert await RpWindow.count() == 0


async def test_delete_without_a_rule_keeps_the_linked_documents(world):
    house = await make_house()
    await house.delete()
    assert await RpDoor.count() == 1
    stale = Link(DBRef("doc_rp_door", ObjectId()), RpDoor)
    assert type(await stale.fetch()) is Link
