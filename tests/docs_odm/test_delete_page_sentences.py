"""docs/odm/delete.md, the sentences about the delete of a query: `hard`,
`with_deleted`, the writer, the refused options and the soft delete count
(BEANI-2362: Q-F37). Each sentence is run on a real server first and then
looked up in the page."""

from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import QueryError
from beanie.fields import Link
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "delete.md"

HARD = (
    "A query `delete()` takes `hard=True` too. On a class with [soft "
    "delete](soft-delete.md) the delete marks the rows and `deleted_count` "
    "is the number of rows marked; `hard=True` removes them for good."
)
DELETE_ALL = (
    "On a class with soft delete, `delete_all()` takes `hard=True` and "
    "`with_deleted=True`: `Note.delete_all(hard=True, with_deleted=True)` "
    "empties the collection."
)
WRITER = (
    "A delete with a `sort`, `skip` or `limit`, or with a criterion on a "
    "linked field, runs in two steps and cannot be queued: with a "
    "`bulk_writer` it raises `QueryError` at the call."
)
REFUSED = (
    "A delete of a query refuses the options of the query that have no "
    "sense for a write (`projection_model`, `ignore_cache`, `max_time_ms`, "
    "the options of a cursor such as `batch_size`): `QueryError` with the "
    "code `query_option_refused` at the call, see [Options a write "
    "refuses](query-options.md#options-a-write-refuses)."
)


class Note(Document):
    text: str

    class Settings:
        name = "doc_delete_sentences_note"
        use_soft_delete = True


class Crate(Document):
    label: str
    weight: int = 0

    class Settings:
        name = "doc_delete_sentences_crate"


class Owner(Document):
    city: str

    class Settings:
        name = "doc_delete_sentences_owner"


class Parcel(Document):
    owner: Link[Owner]

    class Settings:
        name = "doc_delete_sentences_parcel"


class CrateView(BaseModel):
    label: str


def text() -> str:
    return " ".join(PAGE.read_text(encoding="utf8").split())


async def test_a_query_delete_marks_or_removes_and_counts_the_rows(
    fresh: Any,
):
    await fresh(Note)
    await Note.insert_many([Note(text=name) for name in "abcd"])
    marked = await Note.find(Note.text == "a").delete()
    assert marked.deleted_count == 1
    assert await Note.find(with_deleted=True).count() == 4
    assert await Note.find().count() == 3
    removed = await Note.find(Note.text == "b").delete(hard=True)
    assert removed.deleted_count == 1
    assert await Note.find(with_deleted=True).count() == 3
    assert HARD in text()


async def test_delete_all_takes_hard_and_with_deleted(fresh: Any):
    await fresh(Note)
    await Note.insert_many([Note(text=name) for name in "abc"])
    await Note.find(Note.text == "a").delete()
    await Note.delete_all(hard=True)
    assert await Note.find(with_deleted=True).count() == 1
    await Note.delete_all(hard=True, with_deleted=True)
    assert await Note.find(with_deleted=True).count() == 0
    assert DELETE_ALL in text()


async def test_a_delete_in_two_steps_is_refused_with_a_writer_at_the_call(
    fresh: Any,
):
    await fresh(Crate, Owner, Parcel)
    async with BulkWriter() as writer:
        for query in (
            Crate.find().sort("weight"),
            Crate.find().skip(1),
            Crate.find().limit(1),
            Parcel.find(Parcel.owner.city == "Oslo"),
        ):
            with pytest.raises(QueryError):
                query.delete(bulk_writer=writer)
        await Crate.find(Crate.label == "x").delete(bulk_writer=writer)
    assert WRITER in text()


async def test_a_delete_refuses_the_options_that_have_no_sense_for_a_write(
    fresh: Any,
):
    await fresh(Crate)
    refused = (
        Crate.find(max_time_ms=100),
        Crate.find(ignore_cache=True),
        Crate.find(batch_size=2),
        Crate.find().project(CrateView),
    )
    for query in refused:
        with pytest.raises(QueryError) as error:
            query.delete()
        assert error.value.beanie_code == "query_option_refused"
    assert REFUSED in text()
