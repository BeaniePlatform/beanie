"""Deleting a document with links: `delete()` removes only the document,
`DeleteRules.DELETE_LINKS` removes the loaded linked documents through the
whole tree."""

import pytest

from beanie import Document
from beanie.fields import DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract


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
async def house():
    async with init(Lock, Window, Door, House):
        yield await House(
            windows=[
                Window(width=10, height=10, lock=Lock(key=7)),
                Window(width=11, height=11, lock=Lock(key=7)),
            ],
            door=Door(
                window=Window(width=10, height=10, lock=Lock(key=7)),
                locks=[Lock(key=10001), Lock(key=20002)],
            ),
            name="test",
        ).insert(link_rule=WriteRules.WRITE)


async def test_delete_without_a_rule_keeps_the_linked_documents(house):
    door_id = house.door.id
    await house.delete()

    # Plain delete() only removes the house itself: every linked document
    # (door, windows, their locks) is left in place.
    assert await House.all().count() == 0
    assert await Door.get(door_id) is not None
    assert await Window.all().count() > 0
    assert await Lock.all().count() > 0


async def test_delete_links_removes_the_whole_linked_tree(house):
    door_id = house.door.id
    await house.delete(link_rule=DeleteRules.DELETE_LINKS)

    # DeleteRules.DELETE_LINKS cascades the delete through the whole linked
    # tree, not just the house.
    assert await House.all().count() == 0
    assert await Door.get(door_id) is None
    assert await Window.all().count() == 0
    assert await Lock.all().count() == 0
