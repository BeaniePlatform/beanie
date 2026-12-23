"""What the callers of a cascade do (rows L7, L18): insert, save, replace and
delete with a link rule write, remove or mark the linked documents, and run
their hooks. The database after the call and the log of the hooks."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import (
    Delete,
    Insert,
    Replace,
    Save,
    Update,
    after_event,
    before_event,
)
from beanie.fields import BackLink, DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Shop(Document):
    name: str = ""

    @before_event(Insert)
    def b_insert(self):
        CALLS.append(f"b-insert:{self.name}")

    @after_event(Insert)
    def a_insert(self):
        CALLS.append(f"a-insert:{self.name}")

    @before_event(Save)
    def b_save(self):
        CALLS.append(f"b-save:{self.name}")

    @after_event(Save)
    def a_save(self):
        CALLS.append(f"a-save:{self.name}")

    @before_event(Update)
    def b_update(self):
        CALLS.append(f"b-update:{self.name}")

    @before_event(Replace)
    def b_replace(self):
        CALLS.append(f"b-replace:{self.name}")

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"b-delete:{self.name}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"a-delete:{self.name}")


class Author(Document):
    name: str = ""
    shop: Link[Shop] | None = None
    books: list[BackLink["Volume"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )

    @before_event(Insert, Delete, Replace, Save)
    def b(self):
        CALLS.append(f"owner:{self.name}")


class Volume(Document):
    title: str = ""
    author: Link[Author] | None = None


class Box(Document):
    name: str = ""
    shop: Link[Shop] | None = None
    shops: list[Link[Shop]] = Field(default_factory=list)


@pytest.fixture(autouse=True)
def _clean_calls():
    CALLS.clear()
    yield
    CALLS.clear()


@pytest.fixture
async def database():
    async with init(Shop, Box) as database:
        yield database


@pytest.fixture
async def author_database():
    async with init(Shop, Author, Volume) as database:
        yield database


async def count(model) -> int:
    return await model.get_pymongo_collection().count_documents({})


async def test_insert_with_write_inserts_the_linked_document_and_the_owner(
    database,
):
    box = Box(name="b", shop=Shop(name="s"))
    await box.insert(link_rule=WriteRules.WRITE)
    assert await count(Shop) == 1
    assert box.shop.id is not None
    stored = await Box.get(box.id, fetch_links=True)
    assert stored.shop.name == "s"


async def test_insert_with_write_writes_the_back_linked_documents_after_the_owner(
    author_database,
):
    author = Author(name="w")
    author.books = [
        Volume(title="v1", author=author),
        Volume(title="v2", author=author),
    ]
    await author.insert(link_rule=WriteRules.WRITE)
    assert await count(Volume) == 2
    stored = await Author.get(author.id, fetch_links=True)
    assert sorted(v.title for v in stored.books) == ["v1", "v2"]


async def test_a_new_linked_document_runs_only_the_insert_hooks(database):
    box = Box(name="b", shop=Shop(name="s"))
    await box.insert(link_rule=WriteRules.WRITE)
    assert CALLS == ["b-insert:s", "a-insert:s"]


async def test_a_stored_linked_document_runs_the_save_hooks_once(database):
    shop = await Shop(name="s").insert()
    CALLS.clear()
    box = Box(name="b", shop=shop)
    await box.insert(link_rule=WriteRules.WRITE)
    assert CALLS == ["b-save:s", "a-save:s"]


async def test_save_with_write_saves_a_changed_and_a_new_linked_document(
    database,
):
    old = await Shop(name="old").insert()
    old.name = "changed"
    box = Box(name="b", shops=[old, Shop(name="new")])
    await box.save(link_rule=WriteRules.WRITE)
    names = sorted([s.name async for s in Shop.find_all()])
    assert names == ["changed", "new"]
    assert await count(Box) == 1


async def test_replace_with_write_inserts_a_new_linked_document(database):
    box = await Box(name="b").insert()
    box.shop = Shop(name="fresh")
    await box.replace(link_rule=WriteRules.WRITE)
    assert await count(Shop) == 1
    stored = await Box.get(box.id, fetch_links=True)
    assert stored.shop.name == "fresh"


async def test_replace_with_write_replaces_a_stored_linked_document(database):
    shop = await Shop(name="s").insert()
    box = await Box(name="b", shop=shop).insert()
    shop.name = "renamed"
    CALLS.clear()
    await box.replace(link_rule=WriteRules.WRITE)
    assert CALLS == ["b-replace:renamed"]
    assert (await Shop.get(shop.id)).name == "renamed"


async def test_a_delete_cascade_does_not_touch_a_link_that_is_not_loaded(
    database,
):
    shop = await Shop(name="s").insert()
    box = await Box(name="b", shop=shop).insert()
    fresh = await Box.get(box.id)
    await fresh.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert await count(Shop) == 1
    assert await count(Box) == 0


async def test_a_delete_cascade_removes_the_back_linked_documents(
    author_database,
):
    author = await Author(name="w").insert()
    await Volume(title="v", author=author).insert()
    loaded = await Author.get(author.id, fetch_links=True)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert await count(Volume) == 0
    assert await count(Author) == 0


async def test_without_a_link_rule_the_hooks_of_the_linked_documents_do_not_run(
    database,
):
    shop = await Shop(name="s").insert()
    CALLS.clear()
    await Box(name="b", shop=shop).insert()
    assert CALLS == []
