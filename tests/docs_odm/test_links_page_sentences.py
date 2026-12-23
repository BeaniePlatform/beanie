"""Sentences of the pages about links that the code decides: a link met twice,
the limit of ids of a write through a link, `skip_actions` with
`skip_actions_on`, the dump of a link to a class that is not set up, and
`replace_many()` with `link_rule`. The page says what the code does."""

import pytest

from beanie import Document
from beanie.actions import SkipActionsOn
from beanie.exceptions import QueryError
from tests.support.database import init
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs" / "odm"


def page(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


RELATIONS = page("relations.md")
ATOMICITY = page("atomicity.md")
MULTI_DOC_ATOMICITY = page("multi-doc-atomicity.md")
INSERT = page("insert.md")
DELETE = page("delete.md")
SOFT_DELETE = page("soft-delete.md")
DEFINING = page("defining-a-document.md")
MIGRATING = (DOCS.parent / "project" / "migrating-from-2x.md").read_text(
    encoding="utf-8"
)


class Memo(Document):
    text: str = ""


@pytest.fixture
async def database():
    async with init(Memo) as database:
        yield database


def test_a_link_met_twice_is_said_once_as_two_equal_documents():
    assert (
        "A target that appears twice in the list gives two equal documents "
        "(`first == second`), not one object." in RELATIONS
    )
    assert (
        "A link met twice gives two equal documents, not one object."
        in RELATIONS
    )
    assert "gives the same document twice" not in RELATIONS
    assert "gives the same loaded object" not in RELATIONS


def test_the_limit_of_ids_is_the_setting_and_not_a_private_constant():
    for text in (RELATIONS, ATOMICITY, MULTI_DOC_ATOMICITY):
        assert "MAX_IDS" not in text
        assert "linked_write" not in text
    for text in (RELATIONS, MULTI_DOC_ATOMICITY):
        assert "max_linked_ids" in text
    assert "max_linked_ids" in DEFINING


@pytest.mark.parametrize("text", [DELETE, SOFT_DELETE])
def test_skip_actions_with_any_skip_actions_on_is_said_to_raise(text):
    assert (
        "`skip_actions` together with `skip_actions_on` raises `QueryError`: "
        "with `OWNER` as well as with `OWNER_AND_LINKS`, and also with an "
        "empty list (`skip_actions=[]`)." in text
    )
    assert (
        "`OWNER_AND_LINKS` together with `skip_actions=[...]` raises"
        not in text
    )


@pytest.mark.parametrize("member", list(SkipActionsOn))
@pytest.mark.parametrize("names", [[], ["x"]])
async def test_the_code_raises_for_every_member_with_any_list(
    database, member, names
):
    with pytest.raises(QueryError) as caught:
        await Memo().insert(skip_actions=names, skip_actions_on=member)
    assert caught.value.beanie_hint == (
        "Use only one of them: skip_actions or skip_actions_on."
    )


def test_the_dump_of_a_link_to_a_class_that_is_not_set_up_is_said_for_both_modes():
    assert (
        "raises `CollectionNotInitializedError` when a model that holds it "
        "is dumped, in Python mode (`model_dump()`) and in JSON mode "
        '(`model_dump(mode="json")` and `model_dump_json()`)' in RELATIONS
    )
    assert "pydantic wraps it in a `PydanticSerializationError`" in RELATIONS


def test_replace_many_with_link_rule_is_said_on_the_insert_page():
    assert (
        "`replace_many(..., link_rule=WriteRules.WRITE)` writes the linked "
        "documents too, checks everything before it writes anything, and "
        "works on a writer, as `insert_many()` does." in INSERT
    )


def test_the_migration_page_says_a_repeated_link_is_two_equal_documents():
    assert "a repeated link is one object twice" not in MIGRATING
    assert "two equal documents, not one object" in MIGRATING


def test_the_limit_of_ids_is_said_to_hold_for_own_fields_with_sort_skip_limit():
    assert (
        "A criterion on the fields of the document itself has no limit."
        not in RELATIONS
    )
    assert (
        "A criterion on the fields of the document itself has no limit, "
        "unless the query has `sort()`, `skip()` or `limit()`." in RELATIONS
    )
