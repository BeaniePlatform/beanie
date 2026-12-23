"""Without a session the linked documents of one list are written together.
When one of them fails, the others are finished before the error is raised: no
task keeps writing in the background, and the errors of the others are notes
on the one that is raised. `fetch_all_links()` of a new document follows the
same rule."""

import asyncio

import pytest
from bson import DBRef, ObjectId
from pydantic import Field

from beanie import Document
from beanie.actions import Insert, after_event
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature

HOOK_DONE: list[str] = []


class Piece(Document):
    label: str = ""

    @after_event(Insert)
    async def slow_or_bad(self):
        if self.label.startswith("bad"):
            await asyncio.sleep(0.01)
            raise RuntimeError(f"hook of {self.label}")
        await asyncio.sleep(0.15)
        HOOK_DONE.append(self.label)


class Holder(Document):
    pieces: list[Link[Piece]] = Field(default_factory=list)


class Pair(Document):
    first: Link[Piece] | None = None
    second: Link[Piece] | None = None
    finished: list[str] = Field(default_factory=list, exclude=True)

    async def fetch_link(self, field, **kwargs):
        if field == "first":
            await asyncio.sleep(0.01)
            raise RuntimeError("fetch of first")
        await asyncio.sleep(0.15)
        self.finished.append(field)


@pytest.fixture
async def holder_database():
    HOOK_DONE.clear()
    async with init(Piece, Holder) as database:
        yield database
    HOOK_DONE.clear()


@pytest.fixture
async def pair_database():
    HOOK_DONE.clear()
    async with init(Piece, Pair) as database:
        yield database
    HOOK_DONE.clear()


async def test_the_siblings_are_finished_when_one_fails(holder_database):
    holder = Holder(
        pieces=[Piece(label="a"), Piece(label="bad1"), Piece(label="c")]
    )
    with pytest.raises(RuntimeError, match="bad1"):
        await holder.insert(link_rule=WriteRules.WRITE)
    # the slow good ones were finished before the error came out, not left
    # running in the background
    assert sorted(HOOK_DONE) == ["a", "c"]
    stored = sorted(p.label for p in await Piece.find().to_list())
    assert stored == ["a", "bad1", "c"]  # the after hook runs after the row


async def test_the_errors_of_the_others_are_notes_on_the_first(
    holder_database,
):
    holder = Holder(
        pieces=[Piece(label="a"), Piece(label="bad1"), Piece(label="bad2")]
    )
    with pytest.raises(RuntimeError) as caught:
        await holder.insert(link_rule=WriteRules.WRITE)
    notes = " ".join(getattr(caught.value, "__notes__", []))
    texts = [str(caught.value), notes]
    assert any("bad1" in text for text in texts)
    assert any("bad2" in text for text in texts)
    assert "bad2" in notes or "bad1" in notes


async def test_fetch_all_links_of_a_new_document_finishes_its_siblings(
    pair_database,
):
    def link():
        return Link(DBRef("Piece", ObjectId()), Piece)

    pair = Pair(first=link(), second=link())
    with pytest.raises(RuntimeError, match="fetch of first"):
        await pair.fetch_all_links()
    assert pair.finished == ["second"]
