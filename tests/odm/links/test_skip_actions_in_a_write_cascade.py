"""`skip_actions` and `skip_actions_on` of `replace` and `save` with
`link_rule=WriteRules.WRITE`: the rules one to five on the owner and on the
linked documents at every depth.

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
    Insert,
    Replace,
    Save,
    SkipActionsOn,
    Update,
    after_event,
    before_event,
)
from beanie.exceptions import QueryError
from beanie.fields import BackLink, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract

OWNER = SkipActionsOn.OWNER
EVERYTHING = SkipActionsOn.OWNER_AND_LINKS

CALLS: list[str] = []


def hooks(name: str, *events: str, directions: str = "ba") -> list[str]:
    """The calls that are expected for the document `name`."""
    return [f"{d}-{e}:{name}" for d in directions for e in events]


class Recorded:
    """Before and after hooks of the five events. A hook writes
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


class Plain(Document):
    """An owner without hooks."""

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


@pytest.fixture(autouse=True)
def _clean_calls():
    CALLS.clear()
    yield
    CALLS.clear()


@pytest.fixture
async def database():
    async with init(Leaf, Branch, Trunk) as database:
        yield database


@pytest.fixture
async def database_with_plain():
    async with init(Leaf, Branch, Trunk, Plain) as database:
        yield database


@pytest.fixture
async def shelf_database():
    async with init(Shelf, Book) as database:
        yield database


async def do_replace(document, **kwargs):
    return await document.replace(link_rule=WriteRules.WRITE, **kwargs)


async def do_save(document, **kwargs):
    return await document.save(link_rule=WriteRules.WRITE, **kwargs)


# (the call, the events its hooks have on the owner and on an existing
# linked document)
METHODS = [
    pytest.param(do_replace, ("replace",), id="replace"),
    pytest.param(do_save, ("save",), id="save"),
]


async def stored_chain() -> Trunk:
    """A trunk with a branch and a leaf, all written, all with a new note
    that is not written yet. CALLS is empty."""
    leaf = Leaf(name="l")
    branch = Branch(name="b", leaf=leaf)
    trunk = Trunk(name="t", branch=branch)
    await trunk.insert(link_rule=WriteRules.WRITE)
    CALLS.clear()
    trunk.note = branch.note = leaf.note = "new"
    return trunk


async def note_of(model, document) -> str:
    row = await model.get_pymongo_collection().find_one({"_id": document.id})
    return row["note"]


def everything(events, names=("t", "b", "l")) -> list[str]:
    return [call for name in names for call in hooks(name, *events)]


def calls() -> list[str]:
    return sorted(CALLS)


@pytest.mark.parametrize("call, events", METHODS)
async def test_by_default_every_hook_of_the_cascade_runs_once(
    call, events, database
):
    trunk = await stored_chain()
    await call(trunk)
    assert calls() == sorted(everything(events))


@pytest.mark.parametrize("call, events", METHODS)
async def test_rule_1_skip_actions_alone_skips_on_the_owner_only(
    call, events, database
):
    trunk = await stored_chain()
    await call(trunk, skip_actions=[Before])
    assert calls() == sorted(
        hooks("t", *events, directions="a") + everything(events, ("b", "l"))
    )


@pytest.mark.parametrize("call, events", METHODS)
async def test_rule_2_owner_without_a_list_skips_all_owner_actions(
    call, events, database
):
    trunk = await stored_chain()
    await call(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(everything(events, ("b", "l")))
    assert await note_of(Trunk, trunk) == "new"


@pytest.mark.parametrize("call, events", METHODS)
async def test_rule_3_owner_and_links_skips_every_action_and_still_writes(
    call, events, database
):
    trunk = await stored_chain()
    await call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await note_of(Trunk, trunk) == "new"
    assert await note_of(Branch, trunk.branch) == "new"
    assert await note_of(Leaf, trunk.branch.leaf) == "new"


@pytest.mark.parametrize("call, events", METHODS)
@pytest.mark.parametrize(
    "given", [[Before], []], ids=["a-direction", "an-empty-list"]
)
async def test_rule_4_owner_and_links_with_a_list_is_an_error(
    call, events, given, database
):
    trunk = await stored_chain()
    with pytest.raises(QueryError) as caught:
        await call(trunk, skip_actions_on=EVERYTHING, skip_actions=given)
    assert caught.value.beanie_hint == (
        "Use only one of them: skip_actions or skip_actions_on."
    )
    assert CALLS == []
    assert await note_of(Trunk, trunk) == ""
    assert await note_of(Leaf, trunk.branch.leaf) == ""


@pytest.mark.parametrize("call, events", METHODS)
@pytest.mark.parametrize(
    "given", [[Before], []], ids=["a-direction", "an-empty-list"]
)
async def test_rule_5_owner_with_a_list_is_refused_with_the_same_text(
    call, events, given, database
):
    trunk = await stored_chain()
    with pytest.raises(QueryError) as caught:
        await call(trunk, skip_actions_on=OWNER, skip_actions=given)
    assert str(caught.value).startswith(
        "skip_actions and skip_actions_on cannot go together, use one: "
        "skip_actions lists the directions or hook names to skip on the "
        "owner, skip_actions_on=SkipActionsOn.OWNER skips every action of "
        "the owner, SkipActionsOn.OWNER_AND_LINKS those of the linked "
        "documents too"
    )
    assert caught.value.beanie_hint == (
        "Use only one of them: skip_actions or skip_actions_on."
    )
    assert calls() == []
    assert await note_of(Trunk, trunk) == ""


@pytest.mark.parametrize("call, events", METHODS)
async def test_an_empty_list_skips_nothing(call, events, database):
    trunk = await stored_chain()
    await call(trunk, skip_actions=[])
    assert calls() == sorted(everything(events))


@pytest.mark.parametrize("call, events", METHODS)
async def test_the_after_direction_is_skipped_on_the_owner_only(
    call, events, database
):
    trunk = await stored_chain()
    await call(trunk, skip_actions=[After])
    assert calls() == sorted(
        hooks("t", *events, directions="b") + everything(events, ("b", "l"))
    )


@pytest.mark.parametrize("call, events", METHODS)
async def test_a_name_skips_that_hook_on_the_owner_only(
    call, events, database
):
    trunk = await stored_chain()
    name = f"b_{events[0]}"
    await call(trunk, skip_actions=[name])
    assert f"b-{events[0]}:t" not in CALLS
    assert f"b-{events[0]}:b" in CALLS
    assert f"b-{events[0]}:l" in CALLS
    assert len(CALLS) == len(everything(events)) - 1


@pytest.mark.parametrize("call, events", METHODS)
async def test_a_name_that_no_hook_has_is_refused_and_nothing_runs(
    call, events, database
):
    trunk = await stored_chain()
    with pytest.raises(QueryError) as caught:
        await call(trunk, skip_actions=["no_such_hook"])
    assert str(caught.value) == (
        "skip_actions names 'no_such_hook', which is neither a direction "
        "nor a hook of Trunk"
    )
    assert caught.value.beanie_hint == (
        "Pass Before, After or the name of a hook of Trunk: a_delete, "
        "a_insert, a_replace, a_save, a_update, b_delete, b_insert, "
        "b_replace, b_save, b_update."
    )
    assert CALLS == []


@pytest.mark.parametrize("call, events", METHODS)
async def test_an_owner_without_hooks_still_runs_the_hooks_of_the_links(
    call, events, database_with_plain
):
    trunk = await stored_chain()
    plain = Plain(name="x", trunk=trunk)
    await plain.insert(link_rule=WriteRules.WRITE)
    CALLS.clear()
    await call(plain, skip_actions_on=OWNER)
    assert calls() == sorted(everything(events))


@pytest.mark.parametrize("call, events", METHODS)
async def test_an_owner_without_hooks_and_everything_skipped(
    call, events, database_with_plain
):
    trunk = await stored_chain()
    plain = Plain(name="x", trunk=trunk)
    await plain.insert(link_rule=WriteRules.WRITE)
    CALLS.clear()
    await call(plain, skip_actions_on=EVERYTHING)
    assert CALLS == []


@pytest.mark.parametrize("call, events", METHODS)
async def test_every_level_is_skipped_at_depth_three(call, events, database):
    trunk = Trunk(
        name="t",
        branches=[
            Branch(name="b1", leaf=Leaf(name="l1")),
            Branch(name="b2", leaf=Leaf(name="l2")),
        ],
    )
    await trunk.insert(link_rule=WriteRules.WRITE)
    CALLS.clear()
    for branch in trunk.branches:
        branch.note = "new"
        branch.leaf.note = "new"
    await call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await note_of(Leaf, trunk.branches[1].leaf) == "new"


@pytest.mark.parametrize("call, events", METHODS)
async def test_skipping_the_owner_still_runs_the_hooks_at_depth_three(
    call, events, database
):
    trunk = Trunk(name="t", branches=[Branch(name="b1", leaf=Leaf(name="l1"))])
    await trunk.insert(link_rule=WriteRules.WRITE)
    CALLS.clear()
    await call(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(everything(events, ("b1", "l1")))


@pytest.mark.parametrize("call, events", METHODS)
async def test_a_new_linked_document_runs_the_insert_hooks_only(
    call, events, database
):
    trunk = await stored_chain()
    trunk.branches = [Branch(name="n")]
    await call(trunk)
    assert calls() == sorted(everything(events) + hooks("n", "insert"))


@pytest.mark.parametrize("call, events", METHODS)
async def test_a_new_linked_document_is_skipped_too(call, events, database):
    trunk = await stored_chain()
    trunk.branches = [Branch(name="n")]
    await call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert trunk.branches[0].id is not None
    stored = await Branch.get_pymongo_collection().find_one(
        {"_id": trunk.branches[0].id}
    )
    assert stored["name"] == "n"


@pytest.mark.parametrize("call, events", METHODS)
async def test_a_new_linked_document_with_the_owner_skipped(
    call, events, database
):
    trunk = await stored_chain()
    trunk.branches = [Branch(name="n")]
    await call(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(
        everything(events, ("b", "l")) + hooks("n", "insert")
    )


@pytest.mark.parametrize("call, events", METHODS)
async def test_a_back_link_follows_the_same_rules(
    call, events, shelf_database
):
    shelf = Shelf(name="s")
    await shelf.insert()
    book = Book(name="k", shelf=shelf)
    await book.insert()
    shelf = await Shelf.get(shelf.id, fetch_links=True)
    CALLS.clear()
    await call(shelf, skip_actions_on=OWNER)
    assert calls() == sorted(hooks("k", *events))
    CALLS.clear()
    await call(shelf, skip_actions_on=EVERYTHING)
    assert CALLS == []


@pytest.mark.parametrize("call, events", METHODS)
async def test_links_that_are_not_loaded_run_nothing(call, events, database):
    trunk = await stored_chain()
    fresh = await Trunk.get(trunk.id)
    CALLS.clear()
    await call(fresh, skip_actions=[After])
    assert calls() == sorted(hooks("t", *events, directions="b"))


@pytest.mark.parametrize("call, events", METHODS)
async def test_a_text_that_is_not_a_member_is_an_error(call, events, database):
    trunk = await stored_chain()
    with pytest.raises(QueryError) as caught:
        await call(trunk, skip_actions_on="owner")
    assert caught.value.beanie_hint == (
        "Pass SkipActionsOn.OWNER or SkipActionsOn.OWNER_AND_LINKS."
    )
    assert CALLS == []
    assert await note_of(Trunk, trunk) == ""


@pytest.mark.parametrize("call, events", METHODS)
async def test_the_parameters_work_without_a_cascade(call, events, database):
    trunk = await stored_chain()
    method = trunk.replace if events == ("replace",) else trunk.save
    await method(skip_actions_on=OWNER)
    assert CALLS == []
    await method(skip_actions_on=EVERYTHING)
    assert CALLS == []
    with pytest.raises(QueryError):
        await method(skip_actions_on=EVERYTHING, skip_actions=[])


async def test_save_runs_no_update_hook_anywhere_in_the_cascade(database):
    trunk = await stored_chain()
    await do_save(trunk)
    assert [call for call in CALLS if "update" in call] == []
    assert "a-save:t" in CALLS


async def test_save_with_a_list_gives_it_to_the_save_hooks(database):
    trunk = await stored_chain()
    await do_save(trunk, skip_actions=["b_save"])
    assert "b-save:t" not in CALLS
    assert "a-save:t" in CALLS
    # save() runs no Update hook
    assert "b-update:t" not in CALLS
    assert "a-update:t" not in CALLS


async def test_save_skipping_before_leaves_the_after_hook(database):
    trunk = await stored_chain()
    await do_save(trunk, skip_actions=[Before])
    assert "b-save:t" not in CALLS
    assert "a-save:t" in CALLS
