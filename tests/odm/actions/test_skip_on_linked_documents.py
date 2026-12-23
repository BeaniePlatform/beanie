"""`skip_actions` and `skip_actions_on` of the writes that cascade into linked
documents (`link_rule=WriteRules.WRITE`): `replace`, `save`, `insert`,
`create`, `insert_one` and `insert_many`, on the owner and on the linked
documents at every depth. The five rules:

1. `skip_actions` alone skips on the owner only.
2. `skip_actions_on=OWNER` alone skips every action of the owner.
3. `skip_actions_on=OWNER_AND_LINKS` skips every action of the owner and of
   the linked documents (the rows are still written).
4. `OWNER_AND_LINKS` with a list, also an empty one, is a `QueryError`.
5. `OWNER` with a list is a `QueryError` too, the two never go together.

A name in the list skips that hook on the owner, not on the linked
documents. Links that are not loaded run nothing."""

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
    Insert,
    Replace,
    Save,
    SkipActionsOn,
    Update,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.exceptions import QueryError
from beanie.fields import BackLink, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

CALLS: list[str] = []
OWNER = SkipActionsOn.OWNER
EVERYTHING = SkipActionsOn.OWNER_AND_LINKS


def hooks(name: str, *events: str, directions: str = "ba") -> list[str]:
    """The calls that are expected for the document `name`."""
    return [f"{d}-{e}:{name}" for d in directions for e in events]


class Recorded:
    """Before and after hooks of the five write events. A hook writes
    `<b or a>-<event>:<name of the document>` into CALLS."""

    @before_event(Insert)
    def b_insert(self):
        CALLS.append(f"b-insert:{self.name}")

    @after_event(Insert)
    def a_insert(self):
        CALLS.append(f"a-insert:{self.name}")

    @before_event(Replace)
    def b_replace(self):
        CALLS.append(f"b-replace:{self.name}")

    @after_event(Replace)
    def a_replace(self):
        CALLS.append(f"a-replace:{self.name}")

    @before_event(Save)
    def b_save(self):
        CALLS.append(f"b-save:{self.name}")

    @after_event(Save)
    def a_save(self):
        CALLS.append(f"a-save:{self.name}")

    @before_event(Update)
    def b_update(self):
        CALLS.append(f"b-update:{self.name}")

    @after_event(Update)
    def a_update(self):
        CALLS.append(f"a-update:{self.name}")

    @before_event(Delete)
    def b_delete(self):
        CALLS.append(f"b-delete:{self.name}")

    @after_event(Delete)
    def a_delete(self):
        CALLS.append(f"a-delete:{self.name}")


class Leaf(Recorded, Document):
    name: str = ""
    note: str = ""


class Branch(Recorded, Document):
    name: str = ""
    note: str = ""
    leaf: Link[Leaf] | None = None


class Trunk(Recorded, Document):
    name: str = ""
    note: str = ""
    branch: Link[Branch] | None = None
    branches: list[Link[Branch]] = Field(default_factory=list)


class Bare(Document):
    name: str = ""
    trunk: Link[Trunk] | None = None


class Shelf(Recorded, Document):
    name: str = ""
    note: str = ""
    books: list[BackLink["Book"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "shelf"}
    )


class Book(Recorded, Document):
    name: str = ""
    note: str = ""
    shelf: Link[Shelf] | None = None


class Stamp(Document):
    """A linked class whose only hooks are the ValidateOnSave ones."""

    name: str = ""

    @before_event(ValidateOnSave)
    def before_validate(self):
        CALLS.append("before-validate:stamp")

    @after_event(ValidateOnSave)
    def after_validate(self):
        CALLS.append("after-validate:stamp")


class Card(Document):
    name: str = ""
    stamp: Link[Stamp] | None = None


@pytest.fixture
async def ready():
    async with init(Leaf, Branch, Trunk, Bare, Shelf, Book, Stamp, Card):
        CALLS.clear()
        yield
        CALLS.clear()


# ---------------------------------------------------------------- the calls


async def do_replace(document, **kwargs):
    return await document.replace(link_rule=WriteRules.WRITE, **kwargs)


async def do_save(document, **kwargs):
    return await document.save(link_rule=WriteRules.WRITE, **kwargs)


async def do_insert(document, **kwargs):
    return await document.insert(link_rule=WriteRules.WRITE, **kwargs)


async def do_create(document, **kwargs):
    return await document.create(link_rule=WriteRules.WRITE, **kwargs)


async def do_insert_one(document, **kwargs):
    return await type(document).insert_one(
        document, link_rule=WriteRules.WRITE, **kwargs
    )


async def do_insert_many(document, **kwargs):
    return await type(document).insert_many(
        [document], link_rule=WriteRules.WRITE, **kwargs
    )


@dataclass(frozen=True)
class Method:
    """A write: the call, the event its hooks have, and whether the chain is
    stored first (replace and save write what exists, the others insert)."""

    call: Callable[..., Awaitable[Any]]
    event: str
    stored: bool


REPLACE = Method(do_replace, "replace", True)
SAVE = Method(do_save, "save", True)
METHODS = [
    pytest.param(REPLACE, id="replace"),
    pytest.param(SAVE, id="save"),
    pytest.param(Method(do_insert, "insert", False), id="insert"),
    pytest.param(Method(do_create, "insert", False), id="create"),
    pytest.param(Method(do_insert_one, "insert", False), id="insert_one"),
    pytest.param(Method(do_insert_many, "insert", False), id="insert_many"),
]
STORED_METHODS = METHODS[:2]


def chain() -> Trunk:
    return Trunk(
        name="t", branch=Branch(name="b", leaf=Leaf(name="l")), note=""
    )


async def made(method: Method) -> Trunk:
    """A trunk with a branch and a leaf. For replace and save all are
    written, with a new note that is not written yet, and CALLS is empty. For
    the inserts nothing is written yet."""
    trunk = chain()
    if method.stored:
        await trunk.insert(link_rule=WriteRules.WRITE)
        CALLS.clear()
        trunk.note = trunk.branch.note = trunk.branch.leaf.note = "new"
    return trunk


async def made_deep(method: Method) -> Trunk:
    trunk = Trunk(
        name="t",
        branches=[
            Branch(name="b1", leaf=Leaf(name="l1")),
            Branch(name="b2", leaf=Leaf(name="l2")),
        ],
    )
    if method.stored:
        await trunk.insert(link_rule=WriteRules.WRITE)
        CALLS.clear()
        for branch in trunk.branches:
            branch.note = branch.leaf.note = "new"
    return trunk


async def count(model) -> int:
    return await model.get_pymongo_collection().count_documents({})


async def note_of(model, document) -> str:
    row = await model.get_pymongo_collection().find_one({"_id": document.id})
    return row["note"]


async def assert_written(method: Method, trunk: Trunk) -> None:
    """The rows of the chain are written (the skip skips hooks, not rows)."""
    if method.stored:
        assert await note_of(Trunk, trunk) == "new"
        assert await note_of(Branch, trunk.branch) == "new"
        assert await note_of(Leaf, trunk.branch.leaf) == "new"
    else:
        assert await count(Trunk) == 1
        assert await count(Branch) == 1
        assert await count(Leaf) == 1


def everything(event: str, names=("t", "b", "l")) -> list[str]:
    return [call for name in names for call in hooks(name, event)]


def calls() -> list[str]:
    return sorted(CALLS)


@pytest.mark.parametrize("method", METHODS)
async def test_default_everything_runs_once(ready, method):
    trunk = await made(method)
    await method.call(trunk)
    assert calls() == sorted(everything(method.event))


@pytest.mark.parametrize("method", METHODS)
async def test_skip_actions_alone_is_the_owner_only(ready, method):
    trunk = await made(method)
    await method.call(trunk, skip_actions=[Before])
    assert calls() == sorted(
        hooks("t", method.event, directions="a")
        + everything(method.event, ("b", "l"))
    )


@pytest.mark.parametrize("method", METHODS)
async def test_owner_without_a_list_skips_all_owner_actions(ready, method):
    trunk = await made(method)
    await method.call(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(everything(method.event, ("b", "l")))
    await assert_written(method, trunk)


@pytest.mark.parametrize("method", METHODS)
async def test_owner_and_links_skips_everything(ready, method):
    trunk = await made(method)
    await method.call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    await assert_written(method, trunk)


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("given", [[Before], []], ids=["a-direction", "empty"])
async def test_owner_and_links_with_a_list_is_an_error(ready, method, given):
    trunk = await made(method)
    with pytest.raises(QueryError):
        await method.call(
            trunk, skip_actions_on=EVERYTHING, skip_actions=given
        )
    assert CALLS == []
    if method.stored:
        assert await note_of(Trunk, trunk) == ""
        assert await note_of(Leaf, trunk.branch.leaf) == ""
    else:
        assert await count(Trunk) == 0
        assert await count(Leaf) == 0


@pytest.mark.parametrize("method", METHODS)
async def test_owner_with_a_list_is_refused(ready, method):
    trunk = await made(method)
    with pytest.raises(QueryError, match="use one"):
        await method.call(trunk, skip_actions_on=OWNER, skip_actions=[Before])
    assert CALLS == []


@pytest.mark.parametrize("method", METHODS)
async def test_an_empty_list_skips_nothing(ready, method):
    trunk = await made(method)
    await method.call(trunk, skip_actions=[])
    assert calls() == sorted(everything(method.event))


@pytest.mark.parametrize("method", METHODS)
async def test_after_direction_only_on_the_owner(ready, method):
    trunk = await made(method)
    await method.call(trunk, skip_actions=[After])
    assert calls() == sorted(
        hooks("t", method.event, directions="b")
        + everything(method.event, ("b", "l"))
    )


@pytest.mark.parametrize("method", METHODS)
async def test_a_name_skips_that_hook_on_the_owner_only(ready, method):
    trunk = await made(method)
    await method.call(trunk, skip_actions=[f"b_{method.event}"])
    assert f"b-{method.event}:t" not in CALLS
    assert f"b-{method.event}:b" in CALLS
    assert f"b-{method.event}:l" in CALLS
    assert len(CALLS) == len(everything(method.event)) - 1


async def bare_over(method: Method, trunk: Trunk) -> Bare:
    bare = Bare(name="x", trunk=trunk)
    if method.stored:
        await bare.insert(link_rule=WriteRules.WRITE)
        CALLS.clear()
    return bare


@pytest.mark.parametrize("method", METHODS)
async def test_an_owner_without_hooks(ready, method):
    bare = await bare_over(method, await made(method))
    await method.call(bare, skip_actions_on=OWNER)
    assert calls() == sorted(everything(method.event))


@pytest.mark.parametrize("method", METHODS)
async def test_an_owner_without_hooks_and_everything_skipped(ready, method):
    bare = await bare_over(method, await made(method))
    await method.call(bare, skip_actions_on=EVERYTHING)
    assert CALLS == []


@pytest.mark.parametrize("method", METHODS)
async def test_all_levels_skipped_at_depth_three(ready, method):
    trunk = await made_deep(method)
    await method.call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await count(Leaf) == 2
    if method.stored:
        assert await note_of(Leaf, trunk.branches[1].leaf) == "new"


@pytest.mark.parametrize("method", METHODS)
async def test_owner_skip_still_runs_the_hooks_at_depth_three(ready, method):
    trunk = await made_deep(method)
    await method.call(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(
        everything(method.event, ("b1", "l1", "b2", "l2"))
    )


@pytest.mark.parametrize("method", METHODS)
async def test_not_an_enum_is_an_error(ready, method):
    trunk = await made(method)
    with pytest.raises(QueryError):
        await method.call(trunk, skip_actions_on="owner")
    assert CALLS == []
    await assert_not_written_by_error(method, trunk)


async def assert_not_written_by_error(method: Method, trunk: Trunk) -> None:
    if method.stored:
        assert await note_of(Trunk, trunk) == ""
    else:
        assert await count(Trunk) == 0


# ------------------------------------------------ replace and save only


@pytest.mark.parametrize("method", STORED_METHODS)
async def test_a_new_linked_document_runs_insert_only(ready, method):
    trunk = await made(method)
    trunk.branches = [Branch(name="n")]
    await method.call(trunk)
    assert calls() == sorted(everything(method.event) + hooks("n", "insert"))


@pytest.mark.parametrize("method", STORED_METHODS)
async def test_a_new_linked_document_is_skipped_too(ready, method):
    trunk = await made(method)
    trunk.branches = [Branch(name="n")]
    await method.call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert trunk.branches[0].id is not None
    stored = await Branch.get_pymongo_collection().find_one(
        {"_id": trunk.branches[0].id}
    )
    assert stored["name"] == "n"


@pytest.mark.parametrize("method", STORED_METHODS)
async def test_a_new_linked_document_with_the_owner_skipped(ready, method):
    trunk = await made(method)
    trunk.branches = [Branch(name="n")]
    await method.call(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(
        everything(method.event, ("b", "l")) + hooks("n", "insert")
    )


@pytest.mark.parametrize("method", STORED_METHODS)
async def test_a_back_link_follows_the_same_rules(ready, method):
    shelf = Shelf(name="s")
    await shelf.insert()
    await Book(name="k", shelf=shelf).insert()
    shelf = await Shelf.get(shelf.id, fetch_links=True)
    CALLS.clear()
    await method.call(shelf, skip_actions_on=OWNER)
    assert calls() == sorted(hooks("k", method.event))
    CALLS.clear()
    await method.call(shelf, skip_actions_on=EVERYTHING)
    assert CALLS == []


@pytest.mark.parametrize("method", STORED_METHODS)
async def test_links_that_are_not_loaded_run_nothing(ready, method):
    trunk = await made(method)
    unloaded = await Trunk.get(trunk.id)
    CALLS.clear()
    await method.call(unloaded, skip_actions=[After])
    assert calls() == sorted(hooks("t", method.event, directions="b"))


@pytest.mark.parametrize("method", STORED_METHODS)
async def test_the_parameters_work_without_a_cascade(ready, method):
    trunk = await made(method)
    write = trunk.replace if method.event == "replace" else trunk.save
    await write(skip_actions_on=OWNER)
    assert CALLS == []
    await write(skip_actions_on=EVERYTHING)
    assert CALLS == []
    with pytest.raises(QueryError):
        await write(skip_actions_on=EVERYTHING, skip_actions=[])


async def test_save_runs_no_update_hook_anywhere_in_the_cascade(ready):
    trunk = await made(SAVE)
    await do_save(trunk)
    assert [call for call in CALLS if "update" in call] == []
    assert "a-save:t" in CALLS


async def test_save_with_a_list_gives_it_to_the_save_hooks(ready):
    trunk = await made(SAVE)
    await do_save(trunk, skip_actions=["b_save"])
    assert "b-save:t" not in CALLS
    assert "a-save:t" in CALLS
    assert "b-update:t" not in CALLS
    assert "a-update:t" not in CALLS


async def test_save_skip_before_leaves_the_after_hook(ready):
    trunk = await made(SAVE)
    await do_save(trunk, skip_actions=[Before])
    assert "b-save:t" not in CALLS
    assert "a-save:t" in CALLS


# ------------------------------------------------------- the inserts only


@pytest.mark.parametrize("method", METHODS[2:])
async def test_an_existing_linked_document_is_skipped_too(ready, method):
    leaf = await Leaf(name="old").insert()
    CALLS.clear()
    trunk = Trunk(name="t", branch=Branch(name="b", leaf=leaf))
    await method.call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []


@pytest.mark.parametrize(
    "skip, expected",
    [
        ({}, ["before-validate:stamp", "after-validate:stamp"]),
        ({"skip_actions_on": EVERYTHING}, []),
        (
            {"skip_actions_on": OWNER},
            ["before-validate:stamp", "after-validate:stamp"],
        ),
    ],
    ids=["no skip", "owner and links", "owner"],
)
async def test_the_validate_hooks_of_a_linked_document_follow_the_skip(
    ready, skip, expected
):
    card = Card(name="c", stamp=Stamp(name="s"))
    await card.insert(link_rule=WriteRules.WRITE, **skip)
    assert list(CALLS) == expected
