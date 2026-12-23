"""`skip_actions` and `skip_actions_on` of `delete` (plain, `hard=True` and the
soft delete of a class with `use_soft_delete`) with
`DeleteRules.DELETE_LINKS`, and of `restore` with `RestoreRules.RESTORE_LINKS`:
the five rules of the skip on the owner and on the linked documents at every
depth. A linked document that is marked deleted already is left alone in every
mode of a soft delete; a hard delete removes it for good."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import Field

from beanie import Document
from beanie.actions import (
    After,
    Before,
    Delete,
    Restore,
    SkipActionsOn,
    after_event,
    before_event,
)
from beanie.exceptions import QueryError
from beanie.fields import (
    BackLink,
    DeleteRules,
    Link,
    RestoreRules,
    WriteRules,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []
OWNER = SkipActionsOn.OWNER
EVERYTHING = SkipActionsOn.OWNER_AND_LINKS


class Recorded:
    """Before and after hooks of Delete and Restore: `<b or a>-<event>:<name>`
    goes into CALLS."""

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"b-delete:{self.name}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"a-delete:{self.name}")

    @before_event(Restore)
    def b_restore(self):
        CALLS.append(f"b-restore:{self.name}")

    @after_event(Restore)
    def a_restore(self):
        CALLS.append(f"a-restore:{self.name}")


class Leaf(Recorded, Document):
    name: str = ""


class Branch(Recorded, Document):
    name: str = ""
    leaf: Link[Leaf] | None = None


class Trunk(Recorded, Document):
    name: str = ""
    branch: Link[Branch] | None = None
    branches: list[Link[Branch]] = Field(default_factory=list)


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


class Bare(Document):
    name: str = ""
    trunk: Link[Trunk] | None = None


class Shelf(Recorded, Document):
    name: str = ""
    books: list[BackLink["Book"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "shelf"}
    )


class Book(Recorded, Document):
    name: str = ""
    shelf: Link[Shelf] | None = None


MODELS = [
    Leaf,
    Branch,
    Trunk,
    SoftLeaf,
    SoftBranch,
    SoftTrunk,
    Bare,
    Shelf,
    Book,
]


@pytest.fixture
async def ready():
    async with init(*MODELS):
        CALLS.clear()
        yield
        CALLS.clear()


async def delete(document, **kwargs):
    return await document.delete(link_rule=DeleteRules.DELETE_LINKS, **kwargs)


async def hard_delete(document, **kwargs):
    return await document.delete(
        hard=True, link_rule=DeleteRules.DELETE_LINKS, **kwargs
    )


async def stored_plain() -> Trunk:
    trunk = Trunk(name="t", branch=Branch(name="b", leaf=Leaf(name="l")))
    await trunk.insert(link_rule=WriteRules.WRITE)
    loaded = await Trunk.get(trunk.id, fetch_links=True)
    CALLS.clear()
    return loaded


async def stored_soft() -> SoftTrunk:
    trunk = SoftTrunk(
        name="t", branch=SoftBranch(name="b", leaf=SoftLeaf(name="l"))
    )
    await trunk.insert(link_rule=WriteRules.WRITE)
    loaded = await SoftTrunk.get(trunk.id, fetch_links=True)
    CALLS.clear()
    return loaded


@dataclass(frozen=True)
class Case:
    """A delete: the call, how its document is made, the models of the trunk
    and of the leaf, whether a row stays (marked) after the call."""

    call: Callable[..., Awaitable[Any]]
    make: Callable[[], Awaitable[Any]]
    trunk_model: type[Document]
    leaf_model: type[Document]
    kept: bool


CASES = [
    pytest.param(Case(delete, stored_plain, Trunk, Leaf, False), id="delete"),
    pytest.param(
        Case(hard_delete, stored_soft, SoftTrunk, SoftLeaf, False),
        id="hard_delete",
    ),
    pytest.param(
        Case(delete, stored_soft, SoftTrunk, SoftLeaf, True),
        id="soft_delete",
    ),
]

ALL = [
    "b-delete:t",
    "a-delete:t",
    "b-delete:b",
    "a-delete:b",
    "b-delete:l",
    "a-delete:l",
]


def calls() -> list[str]:
    return sorted(CALLS)


async def rows(model) -> int:
    return await model.get_pymongo_collection().count_documents({})


async def marked(model) -> int:
    return await model.get_pymongo_collection().count_documents(
        {"_deleted_at": {"$ne": None}}
    )


async def gone(model, kept) -> None:
    """After the call: the rows are removed, or only marked."""
    if kept:
        assert await rows(model) == 1
        assert await marked(model) == 1
    else:
        assert await rows(model) == 0


@pytest.mark.parametrize("case", CASES)
async def test_default_everything_runs_once(ready, case):
    trunk = await case.make()
    await case.call(trunk)
    assert calls() == sorted(ALL)
    await gone(case.trunk_model, case.kept)
    await gone(case.leaf_model, case.kept)


@pytest.mark.parametrize("case", CASES)
async def test_skip_actions_alone_is_the_owner_only(ready, case):
    trunk = await case.make()
    await case.call(trunk, skip_actions=[Before])
    assert calls() == sorted(ALL[1:])
    await gone(case.trunk_model, case.kept)


@pytest.mark.parametrize("case", CASES)
async def test_owner_without_a_list_skips_all_owner_actions(ready, case):
    trunk = await case.make()
    await case.call(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(ALL[2:])
    await gone(case.trunk_model, case.kept)
    await gone(case.leaf_model, case.kept)


@pytest.mark.parametrize("case", CASES)
async def test_owner_and_links_skips_everything(ready, case):
    trunk = await case.make()
    await case.call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    await gone(case.trunk_model, case.kept)
    await gone(case.leaf_model, case.kept)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("given", [[Before], []], ids=["a-direction", "empty"])
async def test_owner_and_links_with_a_list_is_an_error(ready, case, given):
    trunk = await case.make()
    with pytest.raises(QueryError):
        await case.call(trunk, skip_actions_on=EVERYTHING, skip_actions=given)
    assert CALLS == []
    assert await rows(case.trunk_model) == 1
    assert await rows(case.leaf_model) == 1
    assert await marked(case.trunk_model) == 0
    assert await marked(case.leaf_model) == 0


@pytest.mark.parametrize("case", CASES)
async def test_owner_with_a_list_is_refused(ready, case):
    trunk = await case.make()
    with pytest.raises(QueryError, match="use one"):
        await case.call(trunk, skip_actions_on=OWNER, skip_actions=[After])
    assert CALLS == []


@pytest.mark.parametrize("case", CASES)
async def test_an_empty_list_skips_nothing(ready, case):
    trunk = await case.make()
    await case.call(trunk, skip_actions=[])
    assert calls() == sorted(ALL)


@pytest.mark.parametrize("case", CASES)
async def test_a_name_skips_that_hook_on_the_owner_only(ready, case):
    trunk = await case.make()
    await case.call(trunk, skip_actions=["b_delete"])
    assert "b-delete:t" not in CALLS
    assert "b-delete:b" in CALLS
    assert "b-delete:l" in CALLS
    assert len(CALLS) == len(ALL) - 1


@pytest.mark.parametrize("case", CASES)
async def test_not_an_enum_is_an_error(ready, case):
    trunk = await case.make()
    with pytest.raises(QueryError):
        await case.call(trunk, skip_actions_on="owner")
    assert CALLS == []
    assert await rows(case.trunk_model) == 1
    assert await marked(case.trunk_model) == 0


@pytest.mark.parametrize("case", CASES)
async def test_all_levels_skipped_at_depth_three(ready, case):
    if case.trunk_model is Trunk:
        trunk = Trunk(
            name="t",
            branches=[
                Branch(name="b1", leaf=Leaf(name="l1")),
                Branch(name="b2", leaf=Leaf(name="l2")),
            ],
        )
    else:
        trunk = SoftTrunk(
            name="t",
            branches=[
                SoftBranch(name="b1", leaf=SoftLeaf(name="l1")),
                SoftBranch(name="b2", leaf=SoftLeaf(name="l2")),
            ],
        )
    await trunk.insert(link_rule=WriteRules.WRITE)
    trunk = await case.trunk_model.get(trunk.id, fetch_links=True)
    CALLS.clear()
    await case.call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    if case.kept:
        assert await marked(case.leaf_model) == 2
    else:
        assert await rows(case.leaf_model) == 0


@pytest.mark.parametrize("case", CASES)
async def test_owner_skip_still_runs_the_hooks_at_depth_three(ready, case):
    trunk = await case.make()
    await case.call(trunk, skip_actions_on=OWNER)
    assert "b-delete:l" in CALLS
    assert "a-delete:l" in CALLS


@pytest.mark.parametrize("case", CASES)
async def test_links_that_are_not_loaded_run_nothing(ready, case):
    loaded = await case.make()
    unloaded = await case.trunk_model.get(loaded.id)
    await case.call(unloaded, skip_actions=[After])
    assert calls() == ["b-delete:t"]
    assert await rows(case.leaf_model) == 1
    assert await marked(case.leaf_model) == 0


async def test_an_owner_without_hooks(ready):
    trunk = await stored_plain()
    bare = Bare(name="x", trunk=trunk)
    await bare.insert(link_rule=WriteRules.WRITE)
    bare = await Bare.get(bare.id, fetch_links=True)
    CALLS.clear()
    await delete(bare, skip_actions_on=OWNER)
    assert calls() == sorted(ALL)
    assert await rows(Bare) == 0


async def test_an_owner_without_hooks_and_everything_skipped(ready):
    trunk = await stored_plain()
    bare = Bare(name="x", trunk=trunk)
    await bare.insert(link_rule=WriteRules.WRITE)
    bare = await Bare.get(bare.id, fetch_links=True)
    CALLS.clear()
    await delete(bare, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await rows(Bare) == 0
    assert await rows(Trunk) == 0
    assert await rows(Leaf) == 0


async def test_a_back_link_follows_the_same_rules(ready):
    shelf = Shelf(name="s")
    await shelf.insert()
    await Book(name="k", shelf=shelf).insert()
    shelf = await Shelf.get(shelf.id, fetch_links=True)
    CALLS.clear()
    await delete(shelf, skip_actions_on=OWNER)
    assert calls() == ["a-delete:k", "b-delete:k"]
    assert await rows(Book) == 0


async def test_a_back_link_with_everything_skipped(ready):
    shelf = Shelf(name="s")
    await shelf.insert()
    await Book(name="k", shelf=shelf).insert()
    shelf = await Shelf.get(shelf.id, fetch_links=True)
    CALLS.clear()
    await delete(shelf, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await rows(Book) == 0
    assert await rows(Shelf) == 0


async def test_a_linked_document_that_is_marked_already_is_left_alone(ready):
    trunk = await stored_soft()
    await trunk.branch.leaf.delete()
    CALLS.clear()
    await delete(trunk)
    assert "b-delete:l" not in CALLS
    assert "a-delete:l" not in CALLS
    assert "b-delete:b" in CALLS


async def test_hard_delete_removes_a_marked_linked_document_for_real(ready):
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
    ids=["owner", "owner_and_links", "before"],
)
async def test_a_marked_linked_document_is_left_alone_in_every_mode(
    ready, given
):
    trunk = await stored_soft()
    await trunk.branch.leaf.delete()
    CALLS.clear()
    await delete(trunk, **given)
    assert not [c for c in CALLS if c.endswith(":l")]


async def test_a_plain_linked_document_of_a_soft_owner(ready):
    trunk = SoftTrunk(name="t", plain=Leaf(name="p"))
    await trunk.insert(link_rule=WriteRules.WRITE)
    trunk = await SoftTrunk.get(trunk.id, fetch_links=True)
    CALLS.clear()
    await delete(trunk, skip_actions_on=OWNER)
    assert calls() == ["a-delete:p", "b-delete:p"]
    assert await rows(Leaf) == 0
    assert await marked(SoftTrunk) == 1
    other = SoftTrunk(name="u", plain=Leaf(name="q"))
    await other.insert(link_rule=WriteRules.WRITE)
    other = await SoftTrunk.get(other.id, fetch_links=True)
    CALLS.clear()
    await delete(other, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await rows(Leaf) == 0


async def test_a_repeated_soft_delete_of_a_marked_owner(ready):
    trunk = await stored_soft()
    await delete(trunk)
    CALLS.clear()
    await delete(trunk)
    assert CALLS == []
    await delete(trunk, skip_actions_on=OWNER)
    assert CALLS == []
    with pytest.raises(QueryError):
        await delete(trunk, skip_actions_on=EVERYTHING, skip_actions=[])


async def test_a_plain_linked_document_that_is_removed_runs_as_today(ready):
    trunk = await stored_plain()
    await Leaf.get_pymongo_collection().delete_many({})
    await delete(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(ALL[2:])
    CALLS.clear()
    other = await stored_plain()
    await Leaf.get_pymongo_collection().delete_many({})
    await delete(other, skip_actions_on=EVERYTHING)
    assert CALLS == []


async def test_the_parameters_work_without_a_cascade(ready):
    trunk = await stored_plain()
    await trunk.delete(skip_actions_on=OWNER)
    assert CALLS == []
    assert await rows(Leaf) == 1
    with pytest.raises(QueryError):
        await trunk.delete(skip_actions_on=EVERYTHING, skip_actions=[])


async def test_hard_delete_without_a_cascade_takes_the_parameters(ready):
    trunk = await stored_soft()
    await trunk.delete(hard=True, skip_actions_on=OWNER)
    assert CALLS == []
    assert await rows(SoftTrunk) == 0
    with pytest.raises(QueryError):
        await trunk.delete(
            hard=True, skip_actions_on=EVERYTHING, skip_actions=[]
        )


async def test_a_session_is_given_to_the_cascade():
    async with init(*MODELS) as database:
        CALLS.clear()
        trunk = await stored_plain()
        async with database.client.start_session() as session:
            await delete(trunk, skip_actions_on=EVERYTHING, session=session)
        assert CALLS == []
        assert await rows(Leaf) == 0


async def test_delete_many_of_a_query_has_no_cascade(ready):
    await stored_plain()
    await Trunk.find(Trunk.name == "t").delete()
    assert CALLS == []
    assert await rows(Leaf) == 1


# ------------------------------------------------------------- restore


async def marked_family() -> SoftTrunk:
    """A soft trunk and its soft branch, both marked deleted, loaded with
    their links. CALLS is empty."""
    trunk = SoftTrunk(name="p", branch=SoftBranch(name="c"))
    await trunk.insert(link_rule=WriteRules.WRITE)
    trunk = await SoftTrunk.get(trunk.id, fetch_links=True)
    await trunk.delete(link_rule=DeleteRules.DELETE_LINKS)
    trunk = await SoftTrunk.get(trunk.id, fetch_links=True, with_deleted=True)
    CALLS.clear()
    return trunk


async def test_the_restore_cascade_runs_restore_for_the_owner_then_the_links(
    ready,
):
    trunk = await marked_family()
    await trunk.restore(link_rule=RestoreRules.RESTORE_LINKS)
    assert CALLS == [
        "b-restore:p",
        "b-restore:c",
        "a-restore:c",
        "a-restore:p",
    ]


async def test_the_restore_cascade_with_skip_on_owner_keeps_the_link_hooks(
    ready,
):
    trunk = await marked_family()
    await trunk.restore(
        link_rule=RestoreRules.RESTORE_LINKS, skip_actions_on=OWNER
    )
    assert CALLS == ["b-restore:c", "a-restore:c"]


async def test_the_restore_cascade_with_skip_on_owner_and_links_runs_none(
    ready,
):
    trunk = await marked_family()
    await trunk.restore(
        link_rule=RestoreRules.RESTORE_LINKS, skip_actions_on=EVERYTHING
    )
    assert CALLS == []
    assert not trunk.is_deleted()
    assert not trunk.branch.is_deleted()
