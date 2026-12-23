"""`skip_actions` and `skip_actions_on` of `delete(link_rule=
DeleteRules.DELETE_LINKS)`, of and of `delete(hard=True)`:
the rules one to five on the owner and on the linked documents at every depth.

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
from beanie.fields import BackLink, DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.contract

OWNER = SkipActionsOn.OWNER
EVERYTHING = SkipActionsOn.OWNER_AND_LINKS

CALLS: list[str] = []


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


class Branch(Recorded, Document):
    name: str = ""
    leaf: Link[Leaf] | None = None


class Trunk(Recorded, Document):
    name: str = ""
    branch: Link[Branch] | None = None
    branches: list[Link[Branch]] = Field(default_factory=list)


class Plain(Document):
    """An owner without hooks."""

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


async def delete(document, **kwargs):
    return await document.delete(link_rule=DeleteRules.DELETE_LINKS, **kwargs)


async def hard_delete(document, **kwargs):
    return await document.delete(
        hard=True, link_rule=DeleteRules.DELETE_LINKS, **kwargs
    )


async def stored_plain() -> Trunk:
    trunk = Trunk(name="t", branch=Branch(name="b", leaf=Leaf(name="l")))
    await trunk.insert(link_rule=WriteRules.WRITE)
    trunk = await Trunk.get(trunk.id, fetch_links=True)
    CALLS.clear()
    return trunk


# the two ways to delete a plain owner with its links
CASES = [
    pytest.param(delete, id="delete"),
    pytest.param(hard_delete, id="hard_delete"),
]

ALL = ["b-delete:t", "a-delete:t", "b-delete:b", "a-delete:b"] + [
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


async def gone(model) -> None:
    """After the call: the rows are removed."""
    assert await rows(model) == 0


@pytest.mark.parametrize("call", CASES)
async def test_by_default_every_hook_of_the_cascade_runs_once(call, database):
    trunk = await stored_plain()
    await call(trunk)
    assert calls() == sorted(ALL)
    await gone(Trunk)
    await gone(Leaf)


@pytest.mark.parametrize("call", CASES)
async def test_rule_1_skip_actions_alone_skips_on_the_owner_only(
    call, database
):
    trunk = await stored_plain()
    await call(trunk, skip_actions=[Before])
    assert "b-delete:t" not in CALLS
    assert "a-delete:t" in CALLS
    assert "b-delete:b" in CALLS
    assert "a-delete:l" in CALLS
    assert len(CALLS) == len(ALL) - 1
    await gone(Trunk)


@pytest.mark.parametrize("call", CASES)
async def test_rule_2_owner_without_a_list_skips_all_owner_actions(
    call, database
):
    trunk = await stored_plain()
    await call(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(
        ["b-delete:b", "a-delete:b", "b-delete:l", "a-delete:l"]
    )
    await gone(Trunk)
    await gone(Leaf)


@pytest.mark.parametrize("call", CASES)
async def test_rule_3_owner_and_links_skips_every_action_and_still_deletes(
    call, database
):
    trunk = await stored_plain()
    await call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    await gone(Trunk)
    await gone(Leaf)


@pytest.mark.parametrize("call", CASES)
@pytest.mark.parametrize(
    "given", [[Before], []], ids=["a-direction", "an-empty-list"]
)
async def test_rule_4_owner_and_links_with_a_list_is_an_error(
    call, given, database
):
    trunk = await stored_plain()
    with pytest.raises(QueryError) as caught:
        await call(trunk, skip_actions_on=EVERYTHING, skip_actions=given)
    assert str(caught.value).startswith(SKIPPED_TOGETHER)
    assert caught.value.beanie_hint == (
        "Use only one of them: skip_actions or skip_actions_on."
    )
    assert CALLS == []
    assert await rows(Trunk) == 1
    assert await rows(Leaf) == 1


@pytest.mark.parametrize("call", CASES)
@pytest.mark.parametrize(
    "given", [[After], []], ids=["a-direction", "an-empty-list"]
)
async def test_rule_5_owner_with_a_list_is_refused_with_the_same_text(
    call, given, database
):
    trunk = await stored_plain()
    with pytest.raises(QueryError) as caught:
        await call(trunk, skip_actions_on=OWNER, skip_actions=given)
    assert str(caught.value).startswith(SKIPPED_TOGETHER)
    assert caught.value.beanie_hint == (
        "Use only one of them: skip_actions or skip_actions_on."
    )
    assert CALLS == []


@pytest.mark.parametrize("call", CASES)
async def test_an_empty_list_skips_nothing(call, database):
    trunk = await stored_plain()
    await call(trunk, skip_actions=[])
    assert calls() == sorted(ALL)


@pytest.mark.parametrize("call", CASES)
async def test_a_name_skips_that_hook_on_the_owner_only(call, database):
    trunk = await stored_plain()
    await call(trunk, skip_actions=["b_delete"])
    assert "b-delete:t" not in CALLS
    assert "b-delete:b" in CALLS
    assert "b-delete:l" in CALLS
    assert len(CALLS) == len(ALL) - 1


@pytest.mark.parametrize("call", CASES)
async def test_a_text_that_is_not_a_member_is_an_error(call, database):
    trunk = await stored_plain()
    with pytest.raises(QueryError) as caught:
        await call(trunk, skip_actions_on="owner")
    assert caught.value.beanie_hint == (
        "Pass SkipActionsOn.OWNER or SkipActionsOn.OWNER_AND_LINKS."
    )
    assert CALLS == []
    assert await rows(Trunk) == 1


@pytest.mark.parametrize("call", CASES)
async def test_every_level_is_skipped_at_depth_three(call, database):
    trunk = Trunk(
        name="t",
        branches=[
            Branch(name="b1", leaf=Leaf(name="l1")),
            Branch(name="b2", leaf=Leaf(name="l2")),
        ],
    )
    await trunk.insert(link_rule=WriteRules.WRITE)
    trunk = await Trunk.get(trunk.id, fetch_links=True)
    CALLS.clear()
    await call(trunk, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await rows(Leaf) == 0


@pytest.mark.parametrize("call", CASES)
async def test_skipping_the_owner_still_runs_the_hooks_at_depth_three(
    call, database
):
    trunk = await stored_plain()
    await call(trunk, skip_actions_on=OWNER)
    assert "b-delete:l" in CALLS
    assert "a-delete:l" in CALLS


@pytest.mark.parametrize("call", CASES)
async def test_links_that_are_not_loaded_run_nothing(call, database):
    loaded = await stored_plain()
    fresh = await Trunk.get(loaded.id)
    await call(fresh, skip_actions=[After])
    assert calls() == ["b-delete:t"]
    assert await rows(Leaf) == 1


async def test_an_owner_without_hooks_still_runs_the_hooks_of_the_links(
    database_with_plain,
):
    trunk = await stored_plain()
    plain = Plain(name="x", trunk=trunk)
    await plain.insert(link_rule=WriteRules.WRITE)
    plain = await Plain.get(plain.id, fetch_links=True)
    CALLS.clear()
    await delete(plain, skip_actions_on=OWNER)
    assert calls() == sorted(ALL)
    assert await rows(Plain) == 0


async def test_an_owner_without_hooks_and_everything_skipped(
    database_with_plain,
):
    trunk = await stored_plain()
    plain = Plain(name="x", trunk=trunk)
    await plain.insert(link_rule=WriteRules.WRITE)
    plain = await Plain.get(plain.id, fetch_links=True)
    CALLS.clear()
    await delete(plain, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await rows(Plain) == 0
    assert await rows(Trunk) == 0
    assert await rows(Leaf) == 0


async def test_a_back_link_follows_the_same_rules(shelf_database):
    shelf = Shelf(name="s")
    await shelf.insert()
    await Book(name="k", shelf=shelf).insert()
    shelf = await Shelf.get(shelf.id, fetch_links=True)
    CALLS.clear()
    await delete(shelf, skip_actions_on=OWNER)
    assert calls() == sorted(["b-delete:k", "a-delete:k"])
    assert await rows(Book) == 0


async def test_a_back_link_with_everything_skipped(shelf_database):
    shelf = Shelf(name="s")
    await shelf.insert()
    await Book(name="k", shelf=shelf).insert()
    shelf = await Shelf.get(shelf.id, fetch_links=True)
    CALLS.clear()
    await delete(shelf, skip_actions_on=EVERYTHING)
    assert CALLS == []
    assert await rows(Book) == 0
    assert await rows(Shelf) == 0


async def test_a_plain_linked_document_that_is_removed_runs_its_hooks(
    database,
):
    trunk = await stored_plain()
    await Leaf.get_pymongo_collection().delete_many({})
    await delete(trunk, skip_actions_on=OWNER)
    assert calls() == sorted(
        ["b-delete:b", "a-delete:b", "b-delete:l", "a-delete:l"]
    )
    CALLS.clear()
    other = await stored_plain()
    await Leaf.get_pymongo_collection().delete_many({})
    await delete(other, skip_actions_on=EVERYTHING)
    assert CALLS == []


async def test_the_parameters_work_without_a_cascade(database):
    trunk = await stored_plain()
    await trunk.delete(skip_actions_on=OWNER)
    assert CALLS == []
    assert await rows(Leaf) == 1
    with pytest.raises(QueryError):
        await trunk.delete(skip_actions_on=EVERYTHING, skip_actions=[])


async def test_hard_delete_without_a_cascade_takes_the_parameters(database):
    trunk = await stored_plain()
    await trunk.delete(hard=True, skip_actions_on=OWNER)
    assert CALLS == []
    assert await rows(Trunk) == 0
    with pytest.raises(QueryError):
        await trunk.delete(
            hard=True, skip_actions_on=EVERYTHING, skip_actions=[]
        )


async def test_a_session_is_given_to_the_cascade(database):
    trunk = await stored_plain()
    async with database.client.start_session() as session:
        await delete(trunk, skip_actions_on=EVERYTHING, session=session)
    assert CALLS == []
    assert await rows(Leaf) == 0


async def test_delete_many_of_a_query_has_no_cascade(database):
    await stored_plain()
    await Trunk.find(Trunk.name == "t").delete()
    assert CALLS == []
    assert await rows(Leaf) == 1
