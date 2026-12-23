"""The hooks of a restore cascade run in the same ONE order as a delete
cascade: owner before, linked
before, deeper linked before, deeper linked after, linked after, owner after.
The after hooks of the documents of one list run in the order of the list,
every time."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import Restore, SkipActionsOn, after_event, before_event
from beanie.fields import DeleteRules, Link, RestoreRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []
REPEATS = 20


class Deep(Document):
    label: str = ""

    class Settings:
        use_soft_delete = True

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


async def deleted_three_levels():
    deep = await Deep(label="d").insert()
    child = await Child(label="c", deep=deep).insert()
    owner = await Owner(label="o", child=child).insert()
    loaded = await Owner.get(owner.id, fetch_links=True, nesting_depth=2)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    return await Owner.get(
        owner.id, fetch_links=True, nesting_depth=2, with_deleted=True
    )


async def deleted_four_children():
    children = [await Child(label=f"c{n}").insert() for n in range(4)]
    owner = await Owner(label="o", children=children).insert()
    loaded = await Owner.get(owner.id, fetch_links=True)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    return await Owner.get(owner.id, fetch_links=True, with_deleted=True)


async def test_a_restore_cascade_runs_the_owner_around_the_linked(database):
    owner = await deleted_three_levels()
    CALLS.clear()
    await owner.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert CALLS == [
        "br owner o",
        "br child c",
        "br deep d",
        "ar deep d",
        "ar child c",
        "ar owner o",
    ]


async def test_the_restore_hooks_of_a_list_run_in_the_order_of_the_list(
    database,
):
    owner = await deleted_four_children()
    CALLS.clear()
    await owner.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert CALLS == [
        "br owner o",
        "br child c0",
        "br child c1",
        "br child c2",
        "br child c3",
        "ar child c0",
        "ar child c1",
        "ar child c2",
        "ar child c3",
        "ar owner o",
    ]


async def test_the_after_hooks_of_a_restored_list_keep_the_order_every_time(
    database,
):
    expected = [f"ar child c{n}" for n in range(4)]
    for _ in range(REPEATS):
        await Owner.delete_all(hard=True, with_deleted=True)
        await Child.delete_all(hard=True, with_deleted=True)
        owner = await deleted_four_children()
        CALLS.clear()
        await owner.restore(link_rule=RestoreRules.RESTORE_LINKS)
        after = [call for call in CALLS if call.startswith("ar child")]
        assert after == expected


async def test_skipping_the_owner_leaves_the_order_of_the_linked(database):
    for _ in range(REPEATS):
        await Owner.delete_all(hard=True, with_deleted=True)
        await Child.delete_all(hard=True, with_deleted=True)
        owner = await deleted_four_children()
        CALLS.clear()
        await owner.restore(
            link_rule=RestoreRules.RESTORE_LINKS,
            skip_actions_on=SkipActionsOn.OWNER,
        )
        names = ["c0", "c1", "c2", "c3"]
        assert [f"br child {x}" for x in names] + [
            f"ar child {x}" for x in names
        ] == CALLS
