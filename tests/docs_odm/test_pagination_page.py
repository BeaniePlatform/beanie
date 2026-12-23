"""BEANI-2206: the page docs/odm/pagination.md and the docstring of
`paginate()` say that a query without `sort()` is ordered by `_id`."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import CursorError, QueryError
from beanie.queries import FindMany
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "pagination.md"
SENTENCE = "without `sort()`"


def test_the_page_says_what_paginate_does_without_a_sort():
    text = " ".join(PAGE.read_text(encoding="utf-8").split())
    assert SENTENCE in text
    assert "ordered by `_id`" in text


def test_the_docstring_says_it_too():
    doc = " ".join((FindMany.paginate.__doc__ or "").split())
    assert "without sort()" in doc
    assert "ordered by _id" in doc


class Box(BaseModel):
    width: int


class Parcel(Document):
    label: str
    box: Box
    grid: list[list[int]]

    class Settings:
        name = "doc_pagination_parcel"


CURSOR_SORTS = (
    "so a query sorted by an embedded document cannot be paged with "
    "`cursor`: use `skip` or `after`. A query sorted by a list of lists "
    "cannot be paged with `cursor` or `after` (see the first point): use "
    "`skip`."
)


async def test_a_sort_by_an_embedded_document_pages_by_skip_and_after_not_cursor(
    fresh: Any,
):
    await fresh(Parcel)
    await Parcel.insert_many(
        [
            Parcel(label=name, box=Box(width=width), grid=[[width]])
            for name, width in (("a", 1), ("b", 2), ("c", 3), ("d", 4))
        ]
    )
    first = await Parcel.find().sort("box").paginate(limit=2)
    assert [row.label for row in first.items] == ["a", "b"]
    with pytest.raises(CursorError):
        await Parcel.find().sort("box").paginate(limit=2, cursor=first.next)
    by_skip = await Parcel.find().sort("box").paginate(limit=2, skip=2)
    assert [row.label for row in by_skip.items] == ["c", "d"]
    by_after = (
        await Parcel.find()
        .sort("box")
        .paginate(limit=2, after=first.items[1].id)
    )
    assert [row.label for row in by_after.items] == ["c", "d"]


async def test_a_sort_by_a_list_of_lists_pages_by_skip_only(fresh: Any):
    await fresh(Parcel)
    await Parcel.insert_many(
        [
            Parcel(label=name, box=Box(width=width), grid=[[width]])
            for name, width in (("a", 1), ("b", 2), ("c", 3), ("d", 4))
        ]
    )
    first = await Parcel.find().sort("grid").paginate(limit=2)
    with pytest.raises(QueryError, match="it holds a list"):
        await Parcel.find().sort("grid").paginate(limit=2, cursor=first.next)
    with pytest.raises(QueryError, match="it holds a list"):
        await (
            Parcel.find()
            .sort("grid")
            .paginate(limit=2, after=first.items[1].id)
        )
    by_skip = await Parcel.find().sort("grid").paginate(limit=2, skip=2)
    assert [row.label for row in by_skip.items] == ["c", "d"]
    assert CURSOR_SORTS in " ".join(PAGE.read_text(encoding="utf-8").split())
    assert "use `skip` or `after` then" not in PAGE.read_text(encoding="utf-8")
