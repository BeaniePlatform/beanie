"""BEANI-819 (rows 928 A and 929 A, decisions of Roman): after a FAILED write
the object keeps the changes of the actions and your own edits (nothing is
restored); the database is unchanged. The pages say so once, for every write,
and update.md says that an Update action is for side effects, not for values."""

import pytest
from pymongo import IndexModel
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.actions import Save, Update, before_event
from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs" / "odm"
UPDATE = (DOCS / "update.md").read_text(encoding="utf8")
ATOMICITY = (DOCS / "atomicity.md").read_text(encoding="utf8")

RULE = (
    "after a failed write the object keeps the changes of actions and your "
    "own edits"
)


class Priced(Document):
    code: str
    price: float = 1

    @before_event(Update, Save)
    def touch(self):
        self.price = 5

    class Settings:
        name = "doc_failed_write_819"
        indexes = [IndexModel([("code", 1)], unique=True)]
        use_state_management = True


@pytest.fixture
async def pair(fresh):
    await fresh(Priced)
    await Priced(code="b").insert()
    doc = await Priced(code="a").insert()
    return doc


async def stored(doc):
    row = await Priced.get_pymongo_collection().find_one({"_id": doc.id})
    return row["price"], row["code"]


async def test_a_failed_update_leaves_the_action_change_in_memory(pair):
    doc = pair
    with pytest.raises(DuplicateKeyError):
        await doc.update({"$set": {"code": "b"}})
    assert doc.price == 5
    assert await stored(doc) == (1, "a")
    doc.beanie_state.rollback()
    assert doc.price == 1


async def test_a_failed_save_leaves_the_edits_in_memory(pair):
    doc = pair
    doc.code = "b"
    with pytest.raises(DuplicateKeyError):
        await doc.save()
    assert (doc.price, doc.code) == (5, "b")
    assert await stored(doc) == (1, "a")
    doc.beanie_state.rollback()
    assert (doc.price, doc.code) == (1, "a")


async def test_save_changes_takes_no_on_conflict(pair):
    doc = pair
    doc.code = "c"
    with pytest.raises(TypeError, match="on_conflict"):
        await doc.save_changes(on_conflict="raise")


def test_atomicity_has_the_rule_and_an_example():
    assert "### The object after a failed write" in ATOMICITY
    assert RULE in ATOMICITY.lower()
    assert "do not `save()` it" in ATOMICITY
    assert "beanie_state.rollback()" in ATOMICITY
    assert "`beanie_state.rollback()` if state management is on" in ATOMICITY


def test_update_page_has_the_rule_and_says_actions_are_for_side_effects():
    assert RULE in UPDATE
    assert "(atomicity.md#the-object-after-a-failed-write)" in UPDATE
    assert "not meant to change the values of the object" in UPDATE
