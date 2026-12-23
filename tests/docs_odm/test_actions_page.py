"""docs/odm/actions.md: the examples of the page, with the results that the
page promises."""

import asyncio
from datetime import UTC, datetime

import pytest

from beanie import Document
from beanie.actions import (
    After,
    Before,
    Delete,
    Insert,
    Replace,
    Save,
    SaveChanges,
    SkipActionsOn,
    Update,
    after_event,
    before_event,
    before_field_change,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from beanie.fields import Link, WriteRules

TRACE: list[str] = []


class AcPost(Document):
    title: str
    slug: str = ""
    created: datetime | None = None

    class Settings:
        name = "doc_ac_post"

    @before_event(Insert)
    def stamp(self):
        self.created = datetime.now(UTC)

    @before_event(Insert, Replace)
    def make_slug(self):
        self.slug = self.title.lower().replace(" ", "-")

    @after_event(Insert)
    def after_insert(self):
        TRACE.append("after insert")

    @before_event(Save)
    def before_save(self):
        TRACE.append("before save")

    @before_event(SaveChanges)
    def before_save_changes(self):
        TRACE.append("before save_changes")

    @before_event(Update)
    def before_update(self):
        TRACE.append("before update")

    @before_event(Delete)
    def before_delete(self):
        TRACE.append("before delete")


class AcOrder(Document):
    total: float

    class Settings:
        name = "doc_ac_order"

    @before_event(Insert)
    def check(self):
        if self.total < 0:
            raise ValueError("total must not be negative")


class AcBase(Document):
    class Settings:
        name = "doc_ac_base"

    @before_event(Insert)
    async def parent_first(self):
        TRACE.append("parent")


class AcChild(AcBase):
    class Settings:
        name = "doc_ac_child"

    @before_event(Insert)
    def sync_second(self):
        TRACE.append("sync")

    @before_event(Insert)
    async def async_third(self):
        await asyncio.sleep(0.01)
        TRACE.append("async")

    @before_event(Insert)
    def fourth(self):
        TRACE.append("fourth")


class AcParallel(Document):
    class Settings:
        name = "doc_ac_parallel"

    @before_event(Insert)
    async def first(self):
        TRACE.append("first")

    @before_event(Insert, parallel=True)
    async def notify_a(self):
        TRACE.append("a start")
        await asyncio.sleep(0.05)
        TRACE.append("a end")

    @before_event(Insert, parallel=True)
    async def notify_b(self):
        TRACE.append("b start")
        await asyncio.sleep(0.05)
        TRACE.append("b end")

    @before_event(Insert)
    async def finish(self):
        TRACE.append("finish")


class AcCustomer(Document):
    name: str

    class Settings:
        name = "doc_ac_customer"

    @after_event(Insert)
    def after_insert(self):
        TRACE.append("customer after")


class AcLinked(Document):
    number: int
    customer: Link[AcCustomer]

    class Settings:
        name = "doc_ac_linked"

    @after_event(Insert)
    def after_insert(self):
        TRACE.append("owner after")


class AcPage(Document):
    title: str
    slug: str = ""

    class Settings:
        name = "doc_ac_page"
        use_state_management = True

    @before_field_change("title")
    def refresh_slug(self):
        self.slug = self.title.lower()


@pytest.fixture
async def world(fresh):
    TRACE.clear()
    return await fresh(
        AcPost,
        AcOrder,
        AcBase,
        AcChild,
        AcParallel,
        AcCustomer,
        AcLinked,
        AcPage,
    )


async def test_before_actions_change_what_is_written(world):
    post = await AcPost(title="Hello World").insert()
    assert post.created is not None
    assert post.slug == "hello-world"
    stored = await AcPost.get(post.id)
    assert stored.slug == "hello-world"
    assert stored.created is not None


async def test_a_before_action_that_raises_stops_the_operation(world):
    with pytest.raises(ValueError, match="negative"):
        await AcOrder(total=-1).insert()
    assert await AcOrder.count() == 0


async def test_actions_run_in_order_parent_first_sync_and_async_mixed(world):
    await AcChild().insert()
    assert TRACE == ["parent", "sync", "async", "fourth"]


async def test_parallel_actions_run_together_and_others_wait(world):
    await AcParallel().insert()
    assert TRACE[0] == "first"
    assert set(TRACE[1:3]) == {"a start", "b start"}
    assert set(TRACE[3:5]) == {"a end", "b end"}
    assert TRACE[5] == "finish"


async def test_skip_actions_by_direction_and_by_name(world):
    post = await AcPost(title="Hello World").insert()
    TRACE.clear()
    post.title = "Other Title"
    await post.replace(skip_actions=["make_slug"])
    assert (await AcPost.get(post.id)).slug == "hello-world"
    await post.replace(skip_actions=[Before])
    assert (await AcPost.get(post.id)).slug == "hello-world"
    await post.replace()
    assert (await AcPost.get(post.id)).slug == "other-title"
    TRACE.clear()
    await AcPost(title="x").insert(skip_actions=[After])
    assert TRACE == []
    await AcPost(title="y").insert()
    assert TRACE == ["after insert"]


@pytest.mark.parametrize("text", ["OWNER", "OWNER_AND_LINKS"])
async def test_skip_actions_on_takes_the_member_not_its_string(world, text):
    TRACE.clear()
    with pytest.raises(QueryError) as caught:
        await AcPost(title="x").insert(skip_actions_on=text)
    assert str(caught.value) == (
        "skip_actions_on must be SkipActionsOn.OWNER or "
        f"SkipActionsOn.OWNER_AND_LINKS, got {text!r}"
    )
    assert caught.value.beanie_hint == (
        "Pass SkipActionsOn.OWNER or SkipActionsOn.OWNER_AND_LINKS."
    )
    assert TRACE == []
    await AcPost(title="y").insert(skip_actions_on=SkipActionsOn.OWNER)
    assert TRACE == []


async def test_save_runs_the_save_actions_and_no_update_action(world):
    post = await AcPost(title="a").insert()
    TRACE.clear()
    post.title = "b"
    await post.save()
    assert TRACE == ["before save"]


async def test_set_and_update_run_the_update_actions(world):
    post = await AcPost(title="a").insert()
    TRACE.clear()
    await post.set({AcPost.title: "b"})
    assert TRACE == ["before update"]


async def test_updates_and_deletes_on_a_query_run_no_actions(world):
    await AcPost(title="a").insert()
    TRACE.clear()
    await AcPost.find(AcPost.title == "a").update({"$set": {"slug": "x"}})
    await AcPost.find(AcPost.title == "a").delete()
    assert TRACE == []
    assert await AcPost.count() == 0


async def test_delete_runs_the_delete_actions(world):
    post = await AcPost(title="a").insert()
    TRACE.clear()
    await post.delete()
    assert TRACE == ["before delete"]


async def test_after_actions_of_linked_documents_come_before_the_owner(world):
    owner = AcLinked(number=1, customer=AcCustomer(name="Ann"))
    await owner.insert(link_rule=WriteRules.WRITE)
    assert TRACE == ["customer after", "owner after"]


async def test_with_a_writer_the_after_actions_wait_for_the_commit(world):
    async with BulkWriter() as writer:
        await AcPost.insert_one(AcPost(title="a"), bulk_writer=writer)
        assert "after insert" not in TRACE
    assert TRACE == ["after insert"]


async def test_before_field_change_runs_only_when_the_field_changed(world):
    page = await AcPage(title="Abc").insert()
    assert page.slug == "abc"
    page = await AcPage.get(page.id)
    page.slug = "x"
    await page.save_changes()
    assert (await AcPage.get(page.id)).slug == "x"
    page.title = "Def"
    await page.save_changes()
    assert (await AcPage.get(page.id)).slug == "def"
