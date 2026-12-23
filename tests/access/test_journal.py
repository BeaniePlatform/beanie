"""Journal entries: actor attribution, closing status, and safe error text.

One journal writer in `beanie.platform.access` serves every product (panel, MCP,
assistant, notebook), recording who made a change (`user`, `via`, token name,
never its secret) and refusing writes without leaking raw driver text when the
journal cannot be written.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure

from beanie._odm.utils.error_text import database_error_text
from beanie.exceptions import JournalError
from beanie.platform.access._journal import Journal, journal_collection
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

STORE = "_beanie_admin"
SECRET_HOST = "db-prod-west.internal.example"


@asynccontextmanager
async def _failpoint_db(
    prefix: str,
) -> AsyncIterator[tuple[AsyncMongoClient[Any], AsyncDatabase[Any]]]:
    name = unique_database_name(prefix)
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        try:
            yield client, client[name]
        finally:
            await client.drop_database(name)


async def test_an_entry_says_who_through_which_door_and_with_which_token() -> (
    None
):
    async with scratch_database("acc_jrn_who") as db:
        journal = Journal(db)
        entry = await journal.begin(
            action="update",
            collection="orders",
            doc_ids=["a"],
            detail={"changes": {}},
            user="ann",
            via="mcp",
            token="laptop",
        )
        row = await db[journal_collection(STORE)].find_one({"_id": entry})
        assert row is not None
        assert row["user"] == "ann"
        assert row["via"] == "mcp"
        assert row["token"] == "laptop"
        assert row["status"] == "pending"


async def test_an_entry_with_no_door_is_the_panel() -> None:
    async with scratch_database("acc_jrn_door") as db:
        journal = Journal(db)
        entry = await journal.begin(
            action="insert",
            collection="orders",
            doc_ids=[],
            detail={},
            user="ann",
        )
        row = await db[journal_collection(STORE)].find_one({"_id": entry})
        assert row is not None
        assert row["via"] == "panel"
        assert row.get("token") is None


async def test_an_entry_is_closed_with_its_result() -> None:
    async with scratch_database("acc_jrn_close") as db:
        journal = Journal(db)
        entry = await journal.begin(
            action="delete", collection="orders", doc_ids=["a", "b"], detail={}
        )
        await journal.finish(entry, ok=True, affected=2)
        row = await db[journal_collection(STORE)].find_one({"_id": entry})
        assert row is not None
        assert (row["status"], row["affected"]) == ("done", 2)
        assert row["doc_total"] == 2


async def test_an_unwritable_journal_refuses_with_a_hint_and_no_driver_text() -> (
    None
):
    async with _failpoint_db("acc_jrn_unw") as (client, db):
        journal = Journal(db)
        async with failpoint(
            client,
            data={"failCommands": ["createIndexes"], "errorCode": 13},
        ):
            with pytest.raises(
                JournalError, match="nothing was changed"
            ) as caught:
                await journal.begin(
                    user="ann",
                    via="mcp",
                    token=None,
                    action="insert",
                    collection="orders",
                    doc_ids=[],
                    detail={},
                )
        cause = caught.value.__cause__
        assert isinstance(cause, OperationFailure)
        assert "failCommand" in str(cause)
        message = str(caught.value)
        assert "failCommand" not in message
        assert "full error" not in message
        assert "Unauthorized" in message
        assert caught.value.beanie_hint is not None
        assert STORE in caught.value.beanie_hint


def test_database_error_text_drops_host_and_keeps_code_name() -> None:
    error = OperationFailure(
        f"not authorized on shop to execute command on {SECRET_HOST}",
        code=13,
        details={"codeName": "Unauthorized"},
    )
    text = database_error_text(error)
    assert SECRET_HOST not in text
    assert "Unauthorized" in text


def test_database_error_text_has_a_code_only_when_the_server_gave_one() -> (
    None
):
    refused = OperationFailure(
        "x", code=13, details={"codeName": "Unauthorized"}
    )
    assert database_error_text(refused) == (
        "the database refused the request (Unauthorized, code 13)"
    )
    assert database_error_text(TimeoutError("x")) == (
        "the database refused the request (TimeoutError)"
    )
