"""`hard=True` on a delete (rows D17, D18, D19, D20, D21). Find and delete are
separate: `with_deleted` only decides what a query finds, `hard` only decides
whether what was found is removed for real. Soft is the default."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from tests.support.database import init

pytestmark = pytest.mark.feature


class Chore(Document):
    name: str
    seen: bool = False

    class Settings:
        use_soft_delete = True


class PlainStone(Document):
    name: str


@pytest.fixture
async def database():
    async with init(Chore, PlainStone) as database:
        yield database


@pytest.fixture
async def chores(database):
    """a is live, b was deleted soft, c is live."""
    await Chore(name="a").insert()
    b = await Chore(name="b").insert()
    await Chore(name="c").insert()
    await b.delete()


async def _all() -> list[str]:
    rows = await Chore.find_all(with_deleted=True).to_list()
    return sorted(row.name for row in rows)


async def test_hard_delete_removes_the_found_documents_for_real(
    database, chores
):
    await Chore.find(Chore.name == "a").delete(hard=True)
    assert await _all() == ["b", "c"]


async def test_hard_delete_does_not_touch_the_deleted_ones_unless_asked(
    database,
    chores,
):
    await Chore.find_many().delete(hard=True)
    assert await _all() == ["b"]


async def test_with_deleted_and_hard_delete_remove_the_deleted_ones_too(
    database,
    chores,
):
    await Chore.find_many(with_deleted=True).delete(hard=True)
    assert await _all() == []


async def test_with_deleted_alone_never_removes_rows(database, chores):
    await Chore.find(Chore.name == "a", with_deleted=True).delete()
    assert await _all() == ["a", "b", "c"]
    live = await Chore.find_many().to_list()
    assert sorted(t.name for t in live) == ["c"]


async def test_a_soft_delete_keeps_the_first_deleted_at(database, chores):
    before = await Chore.find_one(Chore.name == "b", with_deleted=True)
    await Chore.find_many(with_deleted=True).delete()
    after = await Chore.find_one(Chore.name == "b", with_deleted=True)
    assert before.beanie_state.deleted_at == after.beanie_state.deleted_at
    assert await Chore.find_many().count() == 0


async def test_delete_all_is_soft_by_default(database, chores):
    await Chore.delete_all()
    assert await _all() == ["a", "b", "c"]
    assert await Chore.find_many().count() == 0


async def test_delete_all_with_hard_delete_removes_the_live_ones(
    database, chores
):
    await Chore.delete_all(hard=True)
    assert await _all() == ["b"]


async def test_delete_all_with_both_flags_empties_the_collection(
    database, chores
):
    await Chore.delete_all(hard=True, with_deleted=True)
    assert await _all() == []


async def test_find_one_delete_takes_the_flag(database, chores):
    await Chore.find_one(Chore.name == "a").delete(hard=True)
    assert await _all() == ["b", "c"]


async def test_delete_many_and_delete_one_take_the_flag(database, chores):
    await Chore.find(Chore.name == "a").delete_many(hard=True)
    await Chore.find_one(Chore.name == "c").delete_one(hard=True)
    assert await _all() == ["b"]


async def test_hard_delete_works_in_a_bulk_writer(database, chores):
    async with BulkWriter() as bulk:
        await Chore.find(Chore.name == "a").delete(hard=True, bulk_writer=bulk)
    assert await _all() == ["b", "c"]


async def test_update_all_skips_deleted_documents_unless_asked(
    database, chores
):
    await Chore.update_all({"$set": {"seen": True}})
    rows = {
        t.name: t.seen
        for t in await Chore.find_all(with_deleted=True).to_list()
    }
    assert rows == {"a": True, "b": False, "c": True}


async def test_update_all_with_deleted_updates_them_too(database, chores):
    await Chore.update_all({"$set": {"seen": True}}, with_deleted=True)
    rows = {
        t.name: t.seen
        for t in await Chore.find_all(with_deleted=True).to_list()
    }
    assert rows == {"a": True, "b": True, "c": True}


async def test_a_model_without_soft_delete_accepts_hard(database):
    # hard=True changes nothing on a class without soft delete
    await PlainStone(name="p").insert()
    await PlainStone.find(PlainStone.name == "p").delete(hard=True)
    assert await PlainStone.find_all().count() == 0
    await PlainStone(name="p").insert()
    await PlainStone.delete_all(hard=True)
    assert await PlainStone.find_all().count() == 0
    # with_deleted is no error on a model without soft delete
    await PlainStone(name="p").insert()
    result = await PlainStone.update_all(
        {"$set": {"name": "q"}}, with_deleted=True
    )
    assert result.modified_count == 1
    await PlainStone.delete_all(with_deleted=True)
    assert await PlainStone.find_all().count() == 0
