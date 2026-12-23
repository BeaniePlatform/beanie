"""The hooks of a delete cascade run in ONE order, for every kind of delete
(a linked document runs its own method with its own hooks, the parent does
not control when they run). The order is: owner before, linked before, deeper
linked before, deeper linked after, linked after, owner after. The after hooks
of the documents of one list run in the order of the list, every time."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import (
    Delete,
    SkipActionsOn,
    after_event,
    before_event,
)
from beanie.fields import BackLink, DeleteRules, Link
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []
REPEATS = 20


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


class Pebble(Document):
    label: str = ""

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"bd pebble {self.label}")


class Plain(Document):
    label: str = ""

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"bd plain {self.label}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"ad plain {self.label}")


class Owner(Document):
    label: str = ""
    child: Link[Child] | None = None
    children: list[Link[Child]] = Field(default_factory=list)
    pebble: Link[Pebble] | None = None
    plain: Link[Plain] | None = None
    backed: list[BackLink["Backed"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "owner"}
    )

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"bd owner {self.label}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"ad owner {self.label}")


class Backed(Document):
    label: str = ""
    owner: Link[Owner] | None = None

    class Settings:
        use_soft_delete = True

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"bd backed {self.label}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"ad backed {self.label}")


class PlainDeep(Document):
    label: str = ""

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"bd plain deep {self.label}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"ad plain deep {self.label}")


class PlainOwner(Document):
    label: str = ""
    deep: Link[PlainDeep] | None = None

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"bd plain owner {self.label}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"ad plain owner {self.label}")


@pytest.fixture
async def database():
    async with init(
        Deep, Child, Pebble, Plain, Owner, Backed, PlainDeep, PlainOwner
    ) as db:
        CALLS.clear()
        yield db
    CALLS.clear()


async def three_levels():
    deep = await Deep(label="d").insert()
    child = await Child(label="c", deep=deep).insert()
    owner = await Owner(label="o", child=child).insert()
    return await Owner.get(owner.id, fetch_links=True, nesting_depth=2)


async def four_children():
    children = [await Child(label=f"c{n}").insert() for n in range(4)]
    owner = await Owner(label="o", children=children).insert()
    return await Owner.get(owner.id, fetch_links=True)


def siblings(kind, labels):
    """The hooks of linked documents of one list: all the before hooks, then
    all the after hooks (the batched order; this is the one place to change
    it)."""
    return [f"bd {kind} {x}" for x in labels] + [
        f"ad {kind} {x}" for x in labels
    ]


FULL_ORDER = [
    "bd owner o",
    "bd child c",
    "bd deep d",
    "ad deep d",
    "ad child c",
    "ad owner o",
]


async def test_a_soft_cascade_runs_the_owner_around_the_linked(database):
    owner = await three_levels()
    CALLS.clear()
    await owner.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == FULL_ORDER


async def test_a_hard_cascade_runs_the_owner_around_the_linked(database):
    owner = await three_levels()
    CALLS.clear()
    await owner.delete(link_rule=DeleteRules.DELETE_LINKS, hard=True)
    assert CALLS == FULL_ORDER


async def test_a_plain_cascade_runs_the_owner_around_the_linked(database):
    deep = await PlainDeep(label="d").insert()
    owner = await PlainOwner(label="o", deep=deep).insert()
    owner = await PlainOwner.get(owner.id, fetch_links=True)
    CALLS.clear()
    await owner.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == [
        "bd plain owner o",
        "bd plain deep d",
        "ad plain deep d",
        "ad plain owner o",
    ]


async def test_a_soft_cascade_runs_the_owner_around_the_back_linked(database):
    owner = await Owner(label="o").insert()
    await Backed(label="k", owner=owner).insert()
    loaded = await Owner.get(owner.id, fetch_links=True)
    assert [b.label for b in loaded.backed] == ["k"]
    CALLS.clear()
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == [
        "bd owner o",
        "bd backed k",
        "ad backed k",
        "ad owner o",
    ]


async def test_a_soft_cascade_with_a_plain_link_runs_the_owner_around(
    database,
):
    pebble = await Pebble(label="p").insert()
    owner = await Owner(label="o", pebble=pebble).insert()
    owner = await Owner.get(owner.id, fetch_links=True)
    CALLS.clear()
    await owner.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == ["bd owner o", "bd pebble p", "ad owner o"]


async def test_the_hooks_of_a_list_run_in_the_order_of_the_list(database):
    owner = await four_children()
    CALLS.clear()
    await owner.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == [
        "bd owner o",
        "bd child c0",
        "bd child c1",
        "bd child c2",
        "bd child c3",
        "ad child c0",
        "ad child c1",
        "ad child c2",
        "ad child c3",
        "ad owner o",
    ]


async def test_the_after_hooks_of_a_soft_list_keep_the_order_every_time(
    database,
):
    expected = [f"ad child c{n}" for n in range(4)]
    for _ in range(REPEATS):
        await Owner.delete_all(hard=True)
        await Child.delete_all(hard=True)
        owner = await four_children()
        CALLS.clear()
        await owner.delete(link_rule=DeleteRules.DELETE_LINKS)
        after = [call for call in CALLS if call.startswith("ad child")]
        assert after == expected


async def test_the_after_hooks_of_a_hard_list_keep_the_order_every_time(
    database,
):
    expected = [f"ad child c{n}" for n in range(4)]
    for _ in range(REPEATS):
        await Owner.delete_all(hard=True)
        await Child.delete_all(hard=True)
        owner = await four_children()
        CALLS.clear()
        await owner.delete(link_rule=DeleteRules.DELETE_LINKS, hard=True)
        after = [call for call in CALLS if call.startswith("ad child")]
        assert after == expected


async def test_the_default_log_of_a_cascade_with_two_tags_and_a_plain_link(
    database,
):
    pebble = await Pebble(label="p").insert()
    children = [await Child(label=f"t{n}").insert() for n in (1, 2)]
    owner = await Owner(label="n", children=children, pebble=pebble).insert()
    owner = await Owner.get(owner.id, fetch_links=True)
    CALLS.clear()
    await owner.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == [
        "bd owner n",
        "bd child t1",
        "bd child t2",
        "bd pebble p",
        "ad child t1",
        "ad child t2",
        "ad owner n",
    ]


async def test_skipping_the_owner_leaves_the_order_of_the_linked(database):
    for _ in range(REPEATS):
        await Owner.delete_all(hard=True)
        await Child.delete_all(hard=True)
        owner = await four_children()
        CALLS.clear()
        await owner.delete(
            link_rule=DeleteRules.DELETE_LINKS,
            skip_actions_on=SkipActionsOn.OWNER,
        )
        assert siblings("child", ["c0", "c1", "c2", "c3"]) == CALLS


async def test_a_plain_link_with_both_hooks_inside_a_soft_owner(database):
    plain = await Plain(label="p").insert()
    owner = await Owner(label="o", plain=plain).insert()
    owner = await Owner.get(owner.id, fetch_links=True)
    CALLS.clear()
    await owner.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert CALLS == [
        "bd owner o",
        "bd plain p",
        "ad plain p",
        "ad owner o",
    ]


async def test_a_hard_cascade_runs_the_owner_around_the_back_linked(database):
    owner = await Owner(label="o").insert()
    await Backed(label="k", owner=owner).insert()
    loaded = await Owner.get(owner.id, fetch_links=True)
    CALLS.clear()
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS, hard=True)
    assert CALLS == [
        "bd owner o",
        "bd backed k",
        "ad backed k",
        "ad owner o",
    ]


async def test_the_link_kinds_of_one_owner_run_in_the_order_of_the_fields(
    database,
):
    single = await Child(label="x").insert()
    many = [await Child(label=f"c{n}").insert() for n in (1, 2)]
    pebble = await Pebble(label="p").insert()
    plain = await Plain(label="q").insert()
    owner = await Owner(
        label="o", child=single, children=many, pebble=pebble, plain=plain
    ).insert()
    owner = await Owner.get(owner.id, fetch_links=True)
    CALLS.clear()
    await owner.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert [
        "bd owner o",
        *siblings("child", ["x"])[:1],
        *siblings("child", ["c1", "c2"])[:2],
        "bd pebble p",
        "bd plain q",
        "ad child x",
        "ad child c1",
        "ad child c2",
        "ad plain q",
        "ad owner o",
    ] == CALLS
