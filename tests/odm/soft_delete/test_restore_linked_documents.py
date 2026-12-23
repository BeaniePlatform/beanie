"""`restore(link_rule=RestoreRules...)` brings the loaded linked documents
back (rows LO4, LO5)."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.fields import DeleteRules, Link, RestoreRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Child(Document):
    name: str = ""

    class Settings:
        use_soft_delete = True


class Pebble(Document):
    name: str = ""


class Parent(Document):
    name: str = ""
    one: Link[Child] | None = None
    many: list[Link[Child]] = []
    plain: Link[Pebble] | None = None

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Child, Pebble, Parent) as database:
        yield database


async def stored_deleted(model, document):
    row = await model.get_pymongo_collection().find_one({"_id": document.id})
    return row["_deleted_at"] is not None


async def deleted_family():
    one = await Child(name="one").insert()
    a = await Child(name="a").insert()
    b = await Child(name="b").insert()
    plain = await Pebble(name="plain").insert()
    parent = await Parent(name="p", one=one, many=[a, b], plain=plain).insert()
    loaded = await Parent.get(parent.id, fetch_links=True)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    loaded = await Parent.get(parent.id, fetch_links=True, with_deleted=True)
    return loaded, one, a, b, plain


async def test_the_default_restores_only_the_document(database):
    parent, one, a, b, _ = await deleted_family()
    assert await stored_deleted(Child, one)
    await parent.restore()
    assert not await stored_deleted(Parent, parent)
    for child in (one, a, b):
        assert await stored_deleted(Child, child)


async def test_do_nothing_is_the_default_by_name(database):
    parent, one, _, _, _ = await deleted_family()
    await parent.restore(link_rule=RestoreRules.DO_NOTHING)
    assert await stored_deleted(Child, one)


async def test_restore_links_brings_the_loaded_links_back(database):
    parent, one, a, b, plain = await deleted_family()
    assert isinstance(parent.one, Child)
    await parent.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert not await stored_deleted(Parent, parent)
    for child in (one, a, b):
        assert not await stored_deleted(Child, child)
    assert not parent.one.is_deleted()
    assert all(not item.is_deleted() for item in parent.many)
    # a plain class has nothing to restore: its row was removed by the
    # delete and stays removed, without an error
    assert await Pebble.get(plain.id) is None


async def test_links_that_are_not_loaded_stay_as_they_are(database):
    parent, one, a, b, _ = await deleted_family()
    unloaded = await Parent.get(parent.id, with_deleted=True)
    assert isinstance(unloaded.one, Link)
    await unloaded.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert not await stored_deleted(Parent, parent)
    for child in (one, a, b):
        assert await stored_deleted(Child, child)


async def test_a_live_owner_still_restores_its_marked_links(database):
    parent, one, a, b, _ = await deleted_family()
    await parent.restore()
    assert not parent.is_deleted()
    await parent.restore(link_rule=RestoreRules.RESTORE_LINKS)
    for child in (one, a, b):
        assert not await stored_deleted(Child, child)


async def test_a_link_that_is_live_already_is_not_written(database):
    one = await Child(name="one").insert()
    parent = await Parent(name="p", one=one).insert()
    loaded = await Parent.get(parent.id, fetch_links=True)
    await loaded.delete()
    loaded = await Parent.get(parent.id, fetch_links=True, with_deleted=True)
    await loaded.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert not await stored_deleted(Child, one)


async def test_restore_links_on_a_bulk_writer_queues_everything(database):
    parent, one, a, b, _ = await deleted_family()
    async with BulkWriter() as writer:
        await parent.restore(
            link_rule=RestoreRules.RESTORE_LINKS, bulk_writer=writer
        )
        assert await stored_deleted(Child, one)
    for child in (one, a, b):
        assert not await stored_deleted(Child, child)
    assert not await stored_deleted(Parent, parent)


async def test_restore_on_a_live_document_without_links_is_quiet(database):
    parent = await Parent(name="p").insert()
    await parent.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert not parent.is_deleted()
