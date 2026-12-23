"""Saving a document with links: the default rule writes only the document,
`WriteRules.WRITE` writes the linked documents first, nested links too, for
`insert`, `save` and `replace`. A link to a document without an id is refused."""

import pytest

from beanie import Document
from beanie.exceptions import DocumentNotSavedError
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Lock(Document):
    key: int


class Window(Document):
    width: int
    height: int
    lock: Link[Lock] | None = None


class Door(Document):
    thickness: int = 10
    window: Link[Window] | None = None
    locks: list[Link[Lock]] | None = None


class House(Document):
    windows: list[Link[Window]]
    door: Link[Door]
    name: str


@pytest.fixture
async def database():
    async with init(Lock, Window, Door, House) as database:
        yield database


def unsaved_house() -> House:
    return House(
        windows=[
            Window(width=10, height=10, lock=Lock(key=7)),
            Window(width=11, height=11, lock=Lock(key=7)),
        ],
        door=Door(
            thickness=10,
            window=Window(width=10, height=10, lock=Lock(key=7)),
            locks=[Lock(key=10001), Lock(key=20002)],
        ),
        name="test",
    )


async def saved_house() -> House:
    return await unsaved_house().insert(link_rule=WriteRules.WRITE)


async def test_rule_do_nothing_refuses_a_linked_document_without_an_id(
    database,
):
    with pytest.raises(DocumentNotSavedError):
        await unsaved_house().insert()


async def test_rule_write(database):
    # A single insert(link_rule=WriteRules.WRITE) must cascade-save every
    # level of the house->door->window->lock tree, not just the house itself:
    # the counts cover the 2 windows of the house (each with its own lock),
    # the window of the door (with its lock) and the door's 2 extra locks.
    await unsaved_house().insert(link_rule=WriteRules.WRITE)
    assert await House.all().count() == 1
    assert await Door.all().count() == 1
    assert await Window.all().count() == 3
    assert await Lock.all().count() == 5


async def test_insert_with_manually_constructed_links(database):
    """Every nesting level (house->door->window->lock, door->locks) gets its
    Link built by hand with `link_from_id()` instead of assigning the
    instance and letting `insert(link_rule=WriteRules.WRITE)` cascade-save
    it: a manually-wired Link tree must insert cleanly too."""
    door = unsaved_house().door
    inserted_locks = [await lock.insert() for lock in door.locks]
    door.locks = [Lock.link_from_id(lock.id) for lock in inserted_locks]

    window_lock = await Lock(key=10).insert()
    window = Window(
        width=10, height=10, lock=Lock.link_from_id(window_lock.id)
    )
    inserted_window = await window.insert()
    door.window = Window.link_from_id(inserted_window.id)

    inserted_door = await door.insert()
    house = unsaved_house()
    house.door = Door.link_from_id(inserted_door.id)

    house = House.model_validate(house)
    await house.insert(link_rule=WriteRules.WRITE)

    assert house.model_dump_json() is not None


async def test_insert_several_links_at_once(database):
    house = House(door=Door(), name="random", windows=[])
    already_saved_window = await Window(width=13, height=23).insert()
    assert already_saved_window.id
    house.windows.append(already_saved_window)

    await house.insert(link_rule=WriteRules.WRITE)

    # Several brand-new (unsaved) linked windows get appended before a
    # single save() call. Each one must come back with its own id populated
    # afterward, proving the write path assigns the inserted ids back to the
    # right instances rather than, say, only the last one appended.
    unsaved_windows = [
        Window(width=11, height=22),
        Window(width=12, height=23),
    ]
    for unsaved_window in unsaved_windows:
        assert unsaved_window.id is None
        house.windows.append(unsaved_window)

    await house.save(link_rule=WriteRules.WRITE)

    for linked_window in house.windows:
        assert isinstance(linked_window, Window)
        assert linked_window.id

    assert all(window.id is not None for window in unsaved_windows)


async def test_replace_with_the_default_rule_leaves_the_linked_alone(database):
    house = await saved_house()
    house.door.thickness = 100
    await house.replace()
    new_house = await House.get(house.id, fetch_links=True)
    assert new_house.door.thickness == 10


async def test_replace_with_write_replaces_the_linked_documents(database):
    house = await saved_house()
    house.door.thickness = 100
    await house.replace(link_rule=WriteRules.WRITE)
    new_house = await House.get(house.id, fetch_links=True)
    assert new_house.door.thickness == 100


async def test_save_with_the_default_rule_leaves_the_linked_alone(database):
    house = await saved_house()
    house.door.thickness = 100
    await house.save()
    new_house = await House.get(house.id, fetch_links=True)
    assert new_house.door.thickness == 10


async def test_save_with_write_saves_new_and_changed_linked_documents(
    database,
):
    house = await saved_house()
    house.door.thickness = 100
    replacement_window = Window(width=100, height=100, lock=Lock(key=100))
    house.windows = [replacement_window]
    assert replacement_window.id is None

    await house.save(link_rule=WriteRules.WRITE)

    assert replacement_window.id is not None
    reloaded_house = await House.get(house.id, fetch_links=True)
    assert reloaded_house.door.thickness == 100
    assert len(reloaded_house.windows) == 1
    saved_window = reloaded_house.windows[0]
    assert (saved_window.width, saved_window.height) == (100, 100)
    assert saved_window.id is not None
    assert isinstance(saved_window.lock, Lock)
    assert saved_window.lock.key == 100
    assert saved_window.lock.id is not None
