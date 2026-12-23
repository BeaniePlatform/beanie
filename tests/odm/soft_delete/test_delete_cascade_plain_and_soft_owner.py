"""What a delete cascade does to plain and soft documents around an owner
(rows LO1, LO2, D29): a plain linked document is removed and a soft one is
marked, a plain owner and a soft owner alike; a repeated cascade handles the
links added later; a marked linked document is skipped but its own links are
walked. The owner wraps the linked documents in the order of the hooks."""

import pytest

from beanie import Document
from beanie.actions import Delete, after_event, before_event
from beanie.fields import DeleteRules, Link
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Shop(Document):
    name: str = ""

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"b-delete:{self.name}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"a-delete:{self.name}")


class SoftShop(Document):
    name: str = ""

    class Settings:
        use_soft_delete = True


class Box(Document):
    name: str = ""
    shop: Link[Shop] | None = None
    soft: Link[SoftShop] | None = None


class SoftBox(Document):
    name: str = ""
    shop: Link[Shop] | None = None
    soft: Link[SoftShop] | None = None

    class Settings:
        use_soft_delete = True


class Memo(Document):
    text: str = ""
    other: Link["Memo"] | None = None

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def note(self):
        CALLS.append(f"note:{self.text}")


@pytest.fixture
async def database():
    async with init(Shop, SoftShop, Box, SoftBox, Memo) as database:
        CALLS.clear()
        yield database
    CALLS.clear()


async def count(model) -> int:
    return await model.get_pymongo_collection().count_documents({})


async def test_a_delete_cascade_removes_a_plain_linked_document_and_marks_a_soft_one(
    database,
):
    shop = await Shop(name="s").insert()
    soft = await SoftShop(name="soft").insert()
    box = await Box(name="b", shop=shop, soft=soft).insert()
    box = await Box.get(box.id, fetch_links=True)
    CALLS.clear()
    await box.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert await count(Shop) == 0
    assert await count(Box) == 0
    assert await count(SoftShop) == 1
    stored = await SoftShop.find_one(SoftShop.id == soft.id, with_deleted=True)
    assert stored.is_deleted()
    assert CALLS == ["b-delete:s", "a-delete:s"]


async def test_a_delete_cascade_removes_the_linked_documents_and_the_owner_and_leaves_a_marked_one(
    database,
):
    shop = await Shop(name="s").insert()
    soft = await SoftShop(name="soft").insert()
    await soft.delete()
    box = await Box(name="b", shop=shop).insert()
    loaded = await Box.get(box.id, fetch_links=True)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert await count(Shop) == 0
    assert await count(Box) == 0
    marked_owner = await SoftBox(name="m", soft=soft).insert()
    loaded_owner = await SoftBox.get(
        marked_owner.id, fetch_links=True, with_deleted=True
    )
    await loaded_owner.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert await count(SoftShop) == 1


async def test_a_soft_delete_cascade_run_again_handles_the_links_added_later(
    database,
):
    box = await SoftBox(name="b").insert()
    await box.delete()
    shop = await Shop(name="late").insert()
    box.shop = shop
    await box.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert await count(Shop) == 0


async def test_a_marked_linked_document_is_skipped_but_its_links_are_walked(
    database,
):
    inner = await Memo(text="inner").insert()
    outer = await Memo(text="outer", other=inner).insert()
    await outer.delete()
    owner = await Memo(text="owner", other=outer).insert()
    loaded = await Memo.get(
        owner.id, fetch_links=True, nesting_depth=2, with_deleted=True
    )
    CALLS.clear()
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == ["note:owner", "note:inner"]
    inner_row = await Memo.find_one(Memo.id == inner.id, with_deleted=True)
    assert inner_row.is_deleted()
