"""`fetch_all_links` reads from the database, not from the cache of the
model. `with_deleted` reaches the soft deleted targets also for a document that
has no id yet."""

from typing import Any

import pytest

from beanie import Document
from beanie.fields import Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class Target(Document):
    value: int = 0

    class Settings:
        use_soft_delete = True


class Holder(Document):
    target: Link[Target] | None = None

    class Settings:
        use_cache = True


@pytest.fixture
async def database():
    async with init(Target, Holder, skip_search_indexes=True) as database:
        await Holder.clear_cache()
        yield database


def unsaved_holder(target: Target) -> Holder:
    link: Any = Link(target.to_ref(), Target)
    return Holder(target=link)


async def test_fetch_all_links_does_not_read_the_cache(database):
    target = await Target(value=1).insert()
    holder = await Holder(target=target).insert()
    first = await Holder.get(holder.id)
    assert first is not None
    await first.fetch_all_links()
    assert isinstance(first.target, Target)
    assert first.target.value == 1
    # the target is changed behind the back of Beanie
    await Target.get_pymongo_collection().update_one(
        {"_id": target.id}, {"$set": {"value": 99}}
    )
    again = await Holder.get(holder.id)
    assert again is not None
    await again.fetch_all_links()
    assert isinstance(again.target, Target)
    assert again.target.value == 99


async def test_with_deleted_reaches_the_targets_of_an_unsaved_document(
    database,
):
    target = await Target(value=5).insert()
    await target.delete()  # soft delete
    unsaved = unsaved_holder(target)
    assert unsaved.id is None
    await unsaved.fetch_all_links(with_deleted=True)
    assert isinstance(unsaved.target, Target)
    assert unsaved.target.value == 5


async def test_without_with_deleted_a_marked_target_stays_a_link(database):
    target = await Target(value=5).insert()
    await target.delete()
    unsaved = unsaved_holder(target)
    await unsaved.fetch_all_links()
    assert isinstance(unsaved.target, Link)
