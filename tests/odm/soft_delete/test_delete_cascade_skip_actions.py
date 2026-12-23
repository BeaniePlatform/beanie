"""`skip_actions` and `skip_actions_on` of a soft `delete(link_rule=
DeleteRules.DELETE_LINKS)`: the rules one to five on the owner and on the
linked documents at every depth (row LO3). The rows stay and are marked.

1. `skip_actions` alone skips on the owner only.
2. `skip_actions_on=SkipActionsOn.OWNER` skips every action of the owner.
3. `skip_actions_on=SkipActionsOn.OWNER_AND_LINKS` skips every action at every
   depth.
4. `OWNER_AND_LINKS` with a list is an error.
5. `OWNER` with a list is an error too: the two parameters never go together.
"""

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import (
    After,
    Before,
    Delete,
    SkipActionsOn,
    after_event,
    before_event,
)
from beanie.exceptions import QueryError
from beanie.fields import DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract

OWNER = SkipActionsOn.OWNER
EVERYTHING = SkipActionsOn.OWNER_AND_LINKS

CALLS: list[str] = []


class Recorded:
    """Before and after hooks of the delete event. A hook writes
    `<b or a>-delete:<name of the document>` into CALLS."""

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"b-delete:{self.name}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"a-delete:{self.name}")


class Leaf(Recorded, Document):
    name: str = ""


class SoftLeaf(Recorded, Document):
    name: str = ""

    class Settings:
        use_soft_delete = True


class SoftBranch(Recorded, Document):
    name: str = ""
    leaf: Link[SoftLeaf] | None = None

    class Settings:
        use_soft_delete = True


class SoftTrunk(Recorded, Document):
    name: str = ""
    branch: Link[SoftBranch] | None = None
    branches: list[Link[SoftBranch]] = Field(default_factory=list)
    plain: Link[Leaf] | None = None

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def database():
    async with init(Leaf, SoftLeaf, SoftBranch, SoftTrunk) as database:
        CALLS.clear()
        yield database
    CALLS.clear()


async def soft_delete(document, **kwargs):
    return await document.delete(link_rule=DeleteRules.DELETE_LINKS, **kwargs)


async def hard_delete(document, **kwargs):
    return await document.delete(
        hard=True, link_rule=DeleteRules.DELETE_LINKS, **kwargs
    )


async def stored_soft() -> SoftTrunk:
    trunk = SoftTrunk(
        name="t", branch=SoftBranch(name="b", leaf=SoftLeaf(name="l"))
    )
    await trunk.insert(link_rule=WriteRules.WRITE)
    trunk = await SoftTrunk.get(trunk.id, fetch_links=True)
    CALLS.clear()
    return trunk


ALL = [
    "b-delete:t",
    "a-delete:t",
    "b-delete:b",
    "a-delete:b",
    "b-delete:l",
    "a-delete:l",
]

SKIPPED_TOGETHER = (
    "skip_actions and skip_actions_on cannot go together, use one: "
    "skip_actions lists the directions or hook names to skip on the owner, "
    "skip_actions_on=SkipActionsOn.OWNER skips every action of the owner, "
    "SkipActionsOn.OWNER_AND_LINKS those of the linked documents too"
)


def calls() -> list[str]:
    return sorted(CALLS)


async def rows(model) -> int:
    return await model.get_pymongo_collection().count_documents({})


async def marked(model) -> int:
    return await model.get_pymongo_collection().count_documents(
        {"_deleted_at": {"$ne": None}}
    )


async def stay_marked(model) -> None:
    """After the call: the row stays and is marked."""
    assert await rows(model) == 1
    assert await marked(model) == 1


async def test_by_default_every_hook_of_the_cascade_runs_once(database):
    trunk = await stored_soft()
    await soft_delete(trunk)
    assert calls() == sorted(ALL)
    await stay_marked(SoftTrunk)
    await stay_marked(SoftLeaf)


async def test_rule_1_skip_actions_alone_skips_on_the_owner_only(database):
    trunk = await stored_soft()
    await soft_delete(trunk, skip_actions=[Before])
    assert "b-delete:t" not in CALLS
    assert "a-delete:t" in CALLS
    assert "b-delete:b" in CALLS
    assert "a-delete:l" in CALLS
    assert len(CALLS) == len(ALL) - 1
    await stay_marked(SoftTrunk)


async def test_rule_2_owner_without_a_list_skips_all_owner_actions(database):
    trunk = await stored_soft()
    await soft_delete(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(
        ["b-delete:b", "a-delete:b", "b-delete:l", "a-delete:l"]
    )
    await stay_marked(SoftTrunk)
    await stay_marked(SoftLeaf)


async def test_rule_3_owner_and_links_skips_every_action_and_still_deletes(
    database,
):
    trunk = await stored_soft()
    await soft_delete(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    await stay_marked(SoftTrunk)
    await stay_marked(SoftLeaf)


@pytest.mark.parametrize(
    "given", [[Before], []], ids=["a-direction", "an-empty-list"]
)
async def test_rule_4_owner_and_links_with_a_list_is_an_error(database, given):
    trunk = await stored_soft()
    with pytest.raises(QueryError) as caught:
        await soft_delete(
            trunk, skip_actions_on=EVERYTHING, skip_actions=given
        )
    assert str(caught.value).startswith(SKIPPED_TOGETHER)
    assert caught.value.beanie_hint == (
        "Use only one of them: skip_actions or skip_actions_on."
    )
    assert CALLS == []
    assert await marked(SoftTrunk) == 0
    assert await marked(SoftLeaf) == 0


@pytest.mark.parametrize(
    "given", [[After], []], ids=["a-direction", "an-empty-list"]
)
async def test_rule_5_owner_with_a_list_is_refused_with_the_same_text(
    database, given
):
    trunk = await stored_soft()
    with pytest.raises(QueryError) as caught:
        await soft_delete(trunk, skip_actions_on=OWNER, skip_actions=given)
    assert str(caught.value).startswith(SKIPPED_TOGETHER)
    assert caught.value.beanie_hint == (
        "Use only one of them: skip_actions or skip_actions_on."
    )
    assert CALLS == []


async def test_an_empty_list_skips_nothing(database):
    trunk = await stored_soft()
    await soft_delete(trunk, skip_actions=[])
    assert calls() == sorted(ALL)


async def test_a_name_skips_that_hook_on_the_owner_only(database):
    trunk = await stored_soft()
    await soft_delete(trunk, skip_actions=["b_delete"])
    assert "b-delete:t" not in CALLS
    assert "b-delete:b" in CALLS
    assert "b-delete:l" in CALLS
    assert len(CALLS) == len(ALL) - 1


async def test_a_text_that_is_not_a_member_is_an_error(database):
    trunk = await stored_soft()
    with pytest.raises(QueryError) as caught:
        await soft_delete(trunk, skip_actions_on="owner")
    assert str(caught.value).startswith(
        "skip_actions_on must be SkipActionsOn.OWNER or "
        "SkipActionsOn.OWNER_AND_LINKS, got 'owner'"
    )
    assert caught.value.beanie_hint == (
        "Pass SkipActionsOn.OWNER or SkipActionsOn.OWNER_AND_LINKS."
    )
    assert CALLS == []
    assert await marked(SoftTrunk) == 0


async def test_every_level_is_skipped_at_depth_three(database):
    trunk = SoftTrunk(
        name="t",
        branches=[
            SoftBranch(name="b1", leaf=SoftLeaf(name="l1")),
            SoftBranch(name="b2", leaf=SoftLeaf(name="l2")),
        ],
    )
    await trunk.insert(link_rule=WriteRules.WRITE)
    trunk = await SoftTrunk.get(trunk.id, fetch_links=True)
    CALLS.clear()
    await soft_delete(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await marked(SoftLeaf) == 2


async def test_skipping_the_owner_still_runs_the_hooks_at_depth_three(
    database,
):
    trunk = await stored_soft()
    await soft_delete(trunk, skip_actions_on=OWNER)
    assert "b-delete:l" in CALLS
    assert "a-delete:l" in CALLS


async def test_links_that_are_not_loaded_run_nothing(database):
    loaded = await stored_soft()
    fresh = await SoftTrunk.get(loaded.id)
    await soft_delete(fresh, skip_actions=[After])
    assert calls() == ["b-delete:t"]
    assert await marked(SoftLeaf) == 0


async def test_a_linked_document_that_is_marked_already_is_left_alone(
    database,
):
    trunk = await stored_soft()
    await trunk.branch.leaf.delete()
    CALLS.clear()
    await soft_delete(trunk)
    assert "b-delete:l" not in CALLS
    assert "a-delete:l" not in CALLS
    assert "b-delete:b" in CALLS


async def test_hard_delete_removes_a_marked_linked_document_for_real(
    database,
):
    trunk = await stored_soft()
    await trunk.branch.leaf.delete()
    CALLS.clear()
    await hard_delete(trunk, skip_actions_on=OWNER)
    assert "b-delete:l" in CALLS
    assert await rows(SoftLeaf) == 0
    other = await stored_soft()
    await other.branch.leaf.delete()
    CALLS.clear()
    await hard_delete(other, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await rows(SoftLeaf) == 0


@pytest.mark.parametrize(
    "given",
    [
        {"skip_actions_on": OWNER},
        {"skip_actions_on": EVERYTHING},
        {"skip_actions": [Before]},
    ],
    ids=["owner", "owner-and-links", "before"],
)
async def test_a_marked_linked_document_is_left_alone_in_every_mode(
    database, given
):
    trunk = await stored_soft()
    await trunk.branch.leaf.delete()
    CALLS.clear()
    await soft_delete(trunk, **given)
    assert not [c for c in CALLS if c.endswith(":l")]


async def test_a_plain_linked_document_of_a_soft_owner(database):
    trunk = SoftTrunk(name="t", plain=Leaf(name="p"))
    await trunk.insert(link_rule=WriteRules.WRITE)
    trunk = await SoftTrunk.get(trunk.id, fetch_links=True)
    CALLS.clear()
    await soft_delete(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(["b-delete:p", "a-delete:p"])
    assert await rows(Leaf) == 0
    assert await marked(SoftTrunk) == 1
    other = SoftTrunk(name="u", plain=Leaf(name="q"))
    await other.insert(link_rule=WriteRules.WRITE)
    other = await SoftTrunk.get(other.id, fetch_links=True)
    CALLS.clear()
    await soft_delete(other, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await rows(Leaf) == 0


async def test_a_repeated_soft_delete_of_a_marked_owner(database):
    trunk = await stored_soft()
    await soft_delete(trunk)
    CALLS.clear()
    await soft_delete(trunk)
    assert CALLS == []
    await soft_delete(trunk, skip_actions_on=OWNER)
    assert CALLS == []
    with pytest.raises(QueryError):
        await soft_delete(trunk, skip_actions_on=EVERYTHING, skip_actions=[])
