"""A cascade queued on a bulk writer keeps the one order of the hooks: the
before hooks run when `delete()` or `restore()` is called, owner first and
then the linked; the after hooks run at `commit()` in the one order, the
deeper linked first and the owner last, the documents of a list in the order
of the list."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Delete, Restore, after_event, before_event
from beanie.bulk import BulkWriter
from beanie.fields import DeleteRules, Link, RestoreRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Deep(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"bd deep {self.label}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"ad deep {self.label}")

    @before_event(Restore)
    def b_restore(self):
        CALLS.append(f"br deep {self.label}")

    @after_event(Restore)
    def a_restore(self):
        CALLS.append(f"ar deep {self.label}")


class Child(Document):
    label: str = ""
    deep: Link[Deep] | None = None

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"bd child {self.label}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"ad child {self.label}")

    @before_event(Restore)
    def b_restore(self):
        CALLS.append(f"br child {self.label}")

    @after_event(Restore)
    def a_restore(self):
        CALLS.append(f"ar child {self.label}")


class Owner(Document):
    label: str = ""
    child: Link[Child] | None = None
    children: list[Link[Child]] = Field(default_factory=list)

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"bd owner {self.label}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"ad owner {self.label}")

    @before_event(Restore)
    def b_restore(self):
        CALLS.append(f"br owner {self.label}")

    @after_event(Restore)
    def a_restore(self):
        CALLS.append(f"ar owner {self.label}")


@pytest.fixture
async def database():
    async with init(Deep, Child, Owner) as db:
        CALLS.clear()
        yield db
    CALLS.clear()


async def stored_owner(*, with_deleted=False):
    deep = await Deep(label="d").insert()
    child = await Child(label="c", deep=deep).insert()
    owner = await Owner(label="o", child=child).insert()
    return await Owner.get(
        owner.id,
        fetch_links=True,
        nesting_depth=2,
        with_deleted=with_deleted,
    )


@pytest.mark.parametrize("hard", [False, True])
async def test_a_queued_delete_cascade_runs_the_owner_around_the_linked(
    database, hard
):
    owner = await stored_owner()
    CALLS.clear()
    writer = BulkWriter()
    await owner.delete(
        link_rule=DeleteRules.DELETE_LINKS, bulk_writer=writer, hard=hard
    )
    assert CALLS == ["bd owner o", "bd child c", "bd deep d"]
    await writer.commit()
    assert CALLS == [
        "bd owner o",
        "bd child c",
        "bd deep d",
        "ad deep d",
        "ad child c",
        "ad owner o",
    ]


async def test_a_queued_restore_cascade_runs_the_owner_around_the_linked(
    database,
):
    owner = await stored_owner()
    await owner.delete(link_rule=DeleteRules.DELETE_LINKS)
    owner = await Owner.get(
        owner.id, fetch_links=True, nesting_depth=2, with_deleted=True
    )
    CALLS.clear()
    writer = BulkWriter()
    await owner.restore(
        link_rule=RestoreRules.RESTORE_LINKS, bulk_writer=writer
    )
    assert CALLS == ["br owner o", "br child c", "br deep d"]
    await writer.commit()
    assert CALLS == [
        "br owner o",
        "br child c",
        "br deep d",
        "ar deep d",
        "ar child c",
        "ar owner o",
    ]


REPEATS = 20
NAMES = ["c0", "c1", "c2", "c3"]


def at_call(prefix):
    return [f"{prefix} owner o"] + [f"{prefix} child {x}" for x in NAMES]


async def four_children_owner(*, deleted):
    children = [await Child(label=x).insert() for x in NAMES]
    owner = await Owner(label="o", children=children).insert()
    loaded = await Owner.get(owner.id, fetch_links=True)
    if deleted:
        await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
        loaded = await Owner.get(owner.id, fetch_links=True, with_deleted=True)
    return loaded


@pytest.mark.parametrize("hard", [False, True])
async def test_a_queued_list_keeps_its_order_at_commit_every_time(
    database, hard
):
    for _ in range(REPEATS):
        await Owner.delete_all(hard=True)
        await Child.delete_all(hard=True)
        owner = await four_children_owner(deleted=False)
        CALLS.clear()
        writer = BulkWriter()
        await owner.delete(
            link_rule=DeleteRules.DELETE_LINKS, bulk_writer=writer, hard=hard
        )
        assert at_call("bd") == CALLS
        await writer.commit()
        assert (
            at_call("bd") + [f"ad child {x}" for x in NAMES] + ["ad owner o"]
            == CALLS
        )


async def test_a_queued_restored_list_keeps_its_order_at_commit_every_time(
    database,
):
    for _ in range(REPEATS):
        await Owner.delete_all(hard=True, with_deleted=True)
        await Child.delete_all(hard=True, with_deleted=True)
        owner = await four_children_owner(deleted=True)
        CALLS.clear()
        writer = BulkWriter()
        await owner.restore(
            link_rule=RestoreRules.RESTORE_LINKS, bulk_writer=writer
        )
        assert at_call("br") == CALLS
        await writer.commit()
        assert (
            at_call("br") + [f"ar child {x}" for x in NAMES] + ["ar owner o"]
            == CALLS
        )
