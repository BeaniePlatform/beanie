"""Without a session the linked documents of one list are written concurrently.

When one of them fails, the others finish before the error is raised: no task
keeps writing in the background, and the errors of the other siblings are
attached as `__notes__` on the raised exception.
"""

import asyncio
from typing import Any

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
    async def slow_or_bad(self) -> None:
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

    async def fetch_link(self, field: str, **kwargs: Any) -> Any:
        if field == "first":
            await asyncio.sleep(0.01)
            raise RuntimeError("fetch of first")
        await asyncio.sleep(0.15)
        self.finished.append(field)


async def test_the_siblings_are_finished_when_one_fails() -> None:
    HOOK_DONE.clear()
    async with init(Piece, Holder):
        holder = Holder(
            pieces=[
                Piece(label="alpha"),
                Piece(label="bad_one"),
                Piece(label="gamma"),
            ]
        )
        with pytest.raises(RuntimeError, match="bad_one"):
            await holder.insert(link_rule=WriteRules.WRITE)
        # Slow healthy siblings finished before the error escaped, rather than
        # running loose in the background.
        assert sorted(HOOK_DONE) == ["alpha", "gamma"]
        stored = sorted(p.label for p in await Piece.find().to_list())
        assert stored == ["alpha", "bad_one", "gamma"]


async def test_the_errors_of_the_others_are_notes_on_the_first() -> None:
    HOOK_DONE.clear()
    async with init(Piece, Holder):
        holder = Holder(
            pieces=[
                Piece(label="alpha"),
                Piece(label="bad_one"),
                Piece(label="bad_two"),
            ]
        )
        with pytest.raises(RuntimeError) as caught:
            await holder.insert(link_rule=WriteRules.WRITE)
        msg = str(caught.value)
        notes = " ".join(getattr(caught.value, "__notes__", []))
        assert ("hook of bad_one" in msg and "hook of bad_two" in notes) or (
            "hook of bad_two" in msg and "hook of bad_one" in notes
        ), (msg, notes)


async def test_fetch_all_links_of_a_new_document_finishes_its_siblings() -> (
    None
):
    async with init(Piece, Pair):
        collection_name = Piece.get_pymongo_collection().name

        def make_link() -> Link[Piece]:
            return Link(DBRef(collection_name, ObjectId()), Piece)

        pair = Pair(first=make_link(), second=make_link())
        with pytest.raises(RuntimeError, match="fetch of first"):
            await pair.fetch_all_links()
        assert pair.finished == ["second"]
