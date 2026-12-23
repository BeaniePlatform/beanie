"""Examples of contracts/interface/odm-write-actions.md (#944): before_event,
after_event, before_field_change, the events and the directions, SkipActionsOn.

`test_ok_*` is a correct behavior, `test_err_*` an error. The body of the
test is copied into the contract (`await fresh(...)` becomes
`init_beanie(...)`).
"""

import asyncio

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
    ValidateOnSave,
    after_event,
    before_event,
    before_field_change,
)
from beanie.exceptions import ChangeTrackingWarning, ModelError
from beanie.fields import Link, WriteRules
from tests.support.database import init

# --------------------------------------------------------------- events


async def test_ok_actions_one_event(fresh):
    seen = []

    class Item(Document):
        name: str

        class Settings:
            name = "iface_actions_item"

        @before_event(Insert)
        def before(self):
            seen.append("before insert")

        @after_event(Insert)
        def after(self):
            seen.append("after insert")

    await fresh(Item)
    await Item(name="a").insert()
    assert seen == ["before insert", "after insert"]


async def test_ok_actions_a_list_of_events(fresh):
    seen = []

    class Item(Document):
        name: str

        class Settings:
            name = "iface_actions_item2"

        @before_event([Insert, Save])
        def before(self):
            seen.append("hook")

    await fresh(Item)
    item = await Item(name="a").insert()
    await item.save()
    assert seen == ["hook", "hook"]  # one hook for two events


async def test_ok_actions_which_method_runs_which_event(fresh):
    seen = []

    class Item(Document):
        name: str

        class Settings:
            name = "iface_actions_item3"
            use_state_management = True

        @before_event(ValidateOnSave)
        def validate(self):
            seen.append("validate")

        @before_event(Insert)
        def on_insert(self):
            seen.append("insert")

        @before_event(Save)
        def on_save(self):
            seen.append("save")

        @before_event(SaveChanges)
        def on_save_changes(self):
            seen.append("save_changes")

        @before_event(Replace)
        def on_replace(self):
            seen.append("replace")

        @before_event(Update)
        def on_update(self):
            seen.append("update")

        @before_event(Delete)
        def on_delete(self):
            seen.append("delete")

    await fresh(Item)
    item = await Item(name="a").insert()
    assert seen == ["validate", "insert"]
    seen.clear()
    await item.save()
    assert seen == ["validate", "save"]
    seen.clear()
    item.name = "b"
    await item.save_changes()
    assert seen == ["validate", "save_changes"]
    seen.clear()
    await item.replace()
    assert seen == ["validate", "replace"]
    seen.clear()
    await item.set({Item.name: "c"})
    assert seen == ["update"]
    seen.clear()
    await item.delete()
    assert seen == ["delete"]


async def test_ok_actions_async_and_sync_in_one_class(fresh):
    seen = []

    class Item(Document):
        name: str

        class Settings:
            name = "iface_actions_item4"

        @before_event(Insert)
        def first(self):
            seen.append("sync")

        @before_event(Insert)
        async def second(self):
            await asyncio.sleep(0)
            seen.append("async")

    await fresh(Item)
    await Item(name="a").insert()
    assert seen == ["sync", "async"]  # each ends before the next starts


async def test_ok_actions_order_of_declaration_and_base_first(fresh):
    seen = []

    class Base(Document):
        name: str

        class Settings:
            name = "iface_actions_base"
            is_root = True

        @before_event(Insert)
        def base_hook(self):
            seen.append("base")

    class Child(Base):
        @before_event(Insert)
        def child_hook(self):
            seen.append("child")

    await fresh(Base, Child)
    await Child(name="a").insert()
    assert seen == ["base", "child"]  # the base class goes first


async def test_ok_actions_parallel_group(fresh):
    seen = []

    class Item(Document):
        name: str

        class Settings:
            name = "iface_actions_item5"

        @before_event(Insert, parallel=True)
        async def slow(self):
            await asyncio.sleep(0.05)
            seen.append("slow")

        @before_event(Insert, parallel=True)
        async def fast(self):
            seen.append("fast")

        @before_event(Insert)
        def last(self):
            seen.append("last")

    await fresh(Item)
    await Item(name="a").insert()
    # the two parallel hooks run together; the next one waits for both
    assert seen == ["fast", "slow", "last"]


async def test_ok_actions_hook_sees_the_id_and_changes_the_row(fresh):
    class Item(Document):
        name: str
        label: str = ""

        class Settings:
            name = "iface_actions_item6"

        @before_event(Insert)
        def put_label(self):
            self.label = f"item-{self.id}"  # the id is already there

    await fresh(Item)
    item = await Item(name="a").insert()
    row = await Item.get_pymongo_collection().find_one({"_id": item.id})
    assert row["label"] == f"item-{item.id}"


async def test_ok_actions_after_hook_of_a_linked_document_goes_first(fresh):
    seen = []

    class Publisher(Document):
        name: str

        class Settings:
            name = "iface_actions_publishers"

        @after_event(Insert)
        def after(self):
            seen.append("publisher")

    class Book(Document):
        title: str
        publisher: Link[Publisher]

        class Settings:
            name = "iface_actions_books"

        @after_event(Insert)
        def after(self):
            seen.append("book")

    await fresh(Publisher, Book)
    book = Book(title="B", publisher=Publisher(name="P"))
    await book.insert(link_rule=WriteRules.WRITE)
    assert seen == ["publisher", "book"]  # the owner is last


async def test_ok_actions_queries_run_no_hooks(fresh):
    seen = []

    class Item(Document):
        name: str

        class Settings:
            name = "iface_actions_item7"

        @before_event([Update, Delete])
        def hook(self):
            seen.append("hook")

    await fresh(Item)
    await Item(name="a").insert()
    await Item.find(Item.name == "a").update({"$set": {"name": "b"}})
    await Item.find(Item.name == "b").delete()
    assert seen == []  # find(...).update() and find(...).delete(): no hooks


def test_ok_actions_skip_actions_on_values(fresh):
    assert [m.value for m in SkipActionsOn] == ["OWNER", "OWNER_AND_LINKS"]
    assert Before.value == "BEFORE"
    assert After.value == "AFTER"


# ---------------------------------------------------- before_field_change


async def test_ok_field_change_runs_when_the_field_changed(fresh):
    runs = []

    class Post(Document):
        title: str
        slug: str = ""

        class Settings:
            name = "iface_field_post"
            use_state_management = True

        @before_field_change("title")
        def make_slug(self):
            runs.append(self.title)
            self.slug = self.title.lower()

    await fresh(Post)
    post = await Post(title="Hello").insert()
    runs.clear()
    post.slug = "manual"
    await post.save()
    assert runs == []  # `title` did not change
    post.title = "World"
    await post.save()
    assert runs == ["World"]
    assert (await Post.get(post.id)).slug == "world"  # the hook's change


async def test_ok_field_change_runs_for_a_new_document(fresh):
    runs = []

    class Post(Document):
        title: str

        class Settings:
            name = "iface_field_post6"
            use_state_management = True

        @before_field_change("title")
        def on_title(self):
            runs.append("title")

    await fresh(Post)
    await Post(title="a").insert()  # no saved state yet: counts as changed
    assert runs == ["title"]


async def test_ok_field_change_several_fields(fresh):
    runs = []

    class Post(Document):
        title: str
        body: str = ""
        other: str = ""

        class Settings:
            name = "iface_field_post2"
            use_state_management = True

        @before_field_change("title", "body")
        def on_text(self):
            runs.append("text")

    await fresh(Post)
    post = await Post(title="a").insert()
    runs.clear()
    post.body = "x"
    await post.save()
    post.other = "y"
    await post.save()
    assert runs == ["text"]  # only the change of `body` started it


async def test_ok_field_change_not_for_update(fresh):
    runs = []

    class Post(Document):
        title: str

        class Settings:
            name = "iface_field_post3"
            use_state_management = True

        @before_field_change("title")
        def on_title(self):
            runs.append("title")

    await fresh(Post)
    post = await Post(title="a").insert()
    runs.clear()
    await post.update({"$set": {"title": "b"}})
    assert runs == []  # update() does not run it


def test_err_actions_unknown_event_at_class_creation():
    with pytest.raises(ModelError, match="is not an event"):

        class Item(Document):
            name: str

            @before_event("bogus")
            def hook(self):
                pass


async def test_err_field_change_unknown_field():
    class Post(Document):
        title: str

        class Settings:
            name = "iface_field_post4"

        @before_field_change("nope")
        def hook(self):
            pass

    with pytest.raises(ModelError, match="unknown field"):
        async with init(Post):
            pass


async def test_err_field_change_without_state_management_warns():
    class Post(Document):
        title: str

        class Settings:
            name = "iface_field_post5"

        @before_field_change("title")
        def hook(self):
            pass

    with pytest.warns(ChangeTrackingWarning, match="runs on every write"):
        async with init(Post):
            pass


async def test_ok_actions_hook_error_in_before_stops_the_write(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_actions_item8"

        @before_event(Insert)
        def refuse(self):
            raise RuntimeError("not allowed")

    await fresh(Item)
    with pytest.raises(RuntimeError, match="not allowed"):
        await Item(name="a").insert()
    assert await Item.find_all().count() == 0  # nothing was written


async def test_ok_actions_hook_error_in_after_comes_after_the_write(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_actions_item9"

        @after_event(Insert)
        def fail(self):
            raise RuntimeError("too late")

    await fresh(Item)
    with pytest.raises(RuntimeError, match="too late"):
        await Item(name="a").insert()
    assert await Item.find_all().count() == 1  # the row is already written


def test_err_actions_before_event_without_an_event_is_refused():
    with pytest.raises(ModelError, match="no event"):

        class Item(Document):
            name: str

            class Settings:
                name = "iface_actions_item10"

            @before_event()
            def hook(self):
                pass
