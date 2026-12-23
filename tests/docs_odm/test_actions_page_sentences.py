"""docs/odm/actions.md, the rows about `replace_one()` of a query and about
`upsert()` of a query (BEANI-2362: Q-F36). Each sentence is run on a real
server first and then looked up in the page."""

from typing import Any

import pytest

from beanie import Document
from beanie.actions import (
    Insert,
    Replace,
    Save,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.operators import Set
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "actions.md"

REPLACE_ROW = (
    "| `find_one().replace_one` | none: the new document is written and no "
    "action runs |"
)
UPSERT_ROW = (
    "| `find().upsert`, `find_one().upsert` | when nothing matched: "
    "`ValidateOnSave`, `Insert` of the `on_insert` document, as `insert`; "
    "when a row matched: none |"
)
LIST_ITEM = (
    "- `replace_one()` of a `find_one()` query: it writes the new document "
    "and runs no action."
)


SEEN: list[str] = []


class Stamped(Document):
    name: str

    class Settings:
        name = "doc_actions_sentences_stamped"

    @before_event(ValidateOnSave)
    def validate_before(self) -> None:
        SEEN.append("before_validate")

    @after_event(ValidateOnSave)
    def validate_after(self) -> None:
        SEEN.append("after_validate")

    @before_event(Replace)
    def replace_before(self) -> None:
        SEEN.append("before_replace")

    @before_event(Save)
    def save_before(self) -> None:
        SEEN.append("before_save")

    @before_event(Insert)
    def insert_before(self) -> None:
        SEEN.append("before_insert")

    @after_event(Insert)
    def insert_after(self) -> None:
        SEEN.append("after_insert")

    @after_event(Replace)
    def replace_after(self) -> None:
        SEEN.append("after_replace")


def text() -> str:
    return " ".join(PAGE.read_text(encoding="utf8").split())


async def test_replace_one_of_a_query_runs_no_action(fresh: Any):
    await fresh(Stamped)
    await Stamped(name="a").insert()
    SEEN.clear()
    await Stamped.find_one(Stamped.name == "a").replace_one(Stamped(name="b"))
    assert SEEN == []
    assert (await Stamped.find_one()).name == "b"
    assert REPLACE_ROW in text()
    assert LIST_ITEM in text()


@pytest.mark.parametrize("form", ["find", "find_one"])
async def test_upsert_of_a_query_runs_the_insert_actions_when_it_inserts(
    fresh: Any, form: str
):
    await fresh(Stamped)
    await Stamped(name="a").insert()
    SEEN.clear()
    start = getattr(Stamped, form)
    matched = await start(Stamped.name == "a").upsert(
        Set({Stamped.name: "a"}), on_insert=Stamped(name="x")
    )
    assert type(matched).__name__ == "WriterResult"
    assert SEEN == []
    doc = Stamped(name="n")
    inserted = await start(Stamped.name == "none").upsert(
        Set({Stamped.name: "none"}), on_insert=doc
    )
    assert type(inserted).__name__ == "WriterResult"
    assert inserted.upserted_id == doc.id
    assert (await Stamped.get(doc.id)).name == "n"
    assert SEEN == [
        "before_validate",
        "after_validate",
        "before_insert",
        "after_insert",
    ]
    assert UPSERT_ROW in text()


def test_parallel_group_errors_rule_in_actions_page():
    body = text()
    assert "first in time" not in body
    assert (
        "When members of a group fail, every member still runs to the end, "
        "the actions after the group do not run, and the first error in "
        "declaration order is raised with the other failures attached as "
        "notes (`error.__notes__`)."
    ) in body
