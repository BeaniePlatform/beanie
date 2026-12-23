"""The journal row of a delete of one document keeps the names of its fields
and no value, whoever made the delete (the panel, the MCP tool, the CLI): the
data service writes it, from the stored document."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

COLLECTION = "delete_journal_notes"
SECRET = "note-secret-4711"


class Note(Document):
    title: str
    body: str = ""

    class Settings:
        name = COLLECTION


@pytest.fixture
async def notes() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_del_journal") as db:
        await init_on(db, Note)
        await db[COLLECTION].insert_many(
            [
                {"_id": 1, "title": "a", "body": SECRET},
                {"_id": 2, "title": "b", "body": SECRET},
                {"_id": 3, "title": "c", "body": SECRET},
            ]
        )
        yield db


def _service(db: AsyncDatabase[Any]) -> DataService:
    return DataService(
        db,
        Policy(mode=Mode.FULL),
        models={COLLECTION: Note},
        journal=Journal(db),
    )


async def _rows(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [
        row
        async for row in db[journal_collection(SERVICE_COLLECTION)].find({})
    ]


async def test_the_delete_of_one_document_keeps_its_field_names_not_values(
    notes: AsyncDatabase[Any],
) -> None:
    await _service(notes).delete(COLLECTION, {"_id": 1}, expected_count=1)
    [row] = await _rows(notes)
    assert row["action"] == "delete"
    assert set(row["detail"]["document"]) == {"_id", "title", "body"}
    assert SECRET not in str(row)


async def test_the_delete_of_many_documents_has_no_document_entry(
    notes: AsyncDatabase[Any],
) -> None:
    await _service(notes).delete(
        COLLECTION, {"_id": {"$in": [2, 3]}}, many=True, expected_count=2
    )
    [row] = await _rows(notes)
    assert "document" not in row["detail"]
    assert SECRET not in str(row)
