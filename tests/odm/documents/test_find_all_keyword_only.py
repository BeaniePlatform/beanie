"""Document.find_all() and its Document.all() alias take every option by name
only, matching docs/odm/call-forms.md (row 1077 A / F27)."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Note(Document):
    title: str
    rank: int


class NoteTitleProjection(BaseModel):
    title: str


@pytest.fixture
async def seeded_notes():
    async with init(Note):
        await Note.insert_many(
            [
                Note(title="first", rank=1),
                Note(title="second", rank=2),
                Note(title="third", rank=3),
            ]
        )
        yield


async def test_find_all_refuses_positional_skip(seeded_notes):
    find_all: Any = Note.find_all
    with pytest.raises(TypeError, match="positional"):
        find_all(1)

    rows = await Note.find_all(skip=1, sort="rank").to_list()
    assert [row.title for row in rows] == ["second", "third"]


async def test_find_all_refuses_positional_skip_and_limit(seeded_notes):
    find_all: Any = Note.find_all
    with pytest.raises(TypeError, match="positional"):
        find_all(0, 2)

    rows = await Note.find_all(skip=0, limit=2, sort="rank").to_list()
    assert [row.title for row in rows] == ["first", "second"]


async def test_find_all_refuses_positional_sort(seeded_notes):
    find_all: Any = Note.find_all
    with pytest.raises(TypeError, match="positional"):
        find_all(None, None, "rank")

    rows = await Note.find_all(sort="-rank").to_list()
    assert [row.title for row in rows] == ["third", "second", "first"]


async def test_find_all_refuses_positional_projection_model(seeded_notes):
    find_all: Any = Note.find_all
    with pytest.raises(TypeError, match="positional"):
        find_all(None, None, None, NoteTitleProjection)

    rows = await Note.find_all(
        sort="rank", projection_model=NoteTitleProjection
    ).to_list()
    assert [row.title for row in rows] == ["first", "second", "third"]
    assert all(type(row) is NoteTitleProjection for row in rows)


async def test_all_alias_refuses_positional_arguments(seeded_notes):
    all_method: Any = Note.all
    with pytest.raises(TypeError, match="positional"):
        all_method(1)

    rows = await Note.all(skip=1, limit=1, sort="rank").to_list()
    assert [row.title for row in rows] == ["second"]
