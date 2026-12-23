"""Scenario tests for init index conflict handling, skip_indexes, and
unreachable server timeout recovery (odm-core.md ODM-39, ODM-68)."""

import time
from typing import Annotated

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import (
    DuplicateKeyError,
    OperationFailure,
    ServerSelectionTimeoutError,
)

from beanie import Document, init_beanie
from beanie.exceptions import ExternalError
from beanie.fields import Indexed
from beanie.testing import reset
from tests.support.database import scratch_database
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.scenario


class PlainRoom(Document):
    code: Annotated[str, Indexed()]

    class Settings:
        name = "rooms"


class UniqueRoom(Document):
    code: Annotated[str, Indexed(unique=True)]

    class Settings:
        name = "rooms"


class SkippedIndexRoom(Document):
    code: Annotated[str, Indexed(unique=True)]


class Note(Document):
    title: str


async def test_index_conflict_allow_dropping_and_skip_indexes() -> None:
    async with scratch_database("odm_init_idx") as database:
        await init_beanie(database=database, document_models=[PlainRoom])
        initial_indexes = await PlainRoom.index_names()
        assert "code_1" in initial_indexes

        reset()
        with pytest.raises(OperationFailure):
            await init_beanie(
                database=database,
                document_models=[UniqueRoom],
                allow_index_dropping=False,
            )

        reset()
        await init_beanie(
            database=database,
            document_models=[UniqueRoom],
            allow_index_dropping=True,
        )
        await UniqueRoom(code="A-101").insert()
        with pytest.raises(DuplicateKeyError):
            await UniqueRoom(code="A-101").insert()

        await init_beanie(
            database=database,
            document_models=[SkippedIndexRoom],
            skip_indexes=True,
        )
        assert await SkippedIndexRoom.index_names() == []
        await SkippedIndexRoom(code="DUP").insert()
        await SkippedIndexRoom(code="DUP").insert()
        assert await SkippedIndexRoom.count() == 2


async def test_unreachable_server_timeout_and_subsequent_recovery() -> None:
    unreachable_client = AsyncMongoClient(
        closed_dsn("unreachable_db", timeout_ms=500)
    )
    try:
        started = time.monotonic()
        with pytest.raises(ExternalError) as caught:
            await init_beanie(
                database=unreachable_client["unreachable_db"],
                document_models=[Note],
            )
        elapsed = time.monotonic() - started
        assert elapsed < 5.0
        assert isinstance(caught.value, ServerSelectionTimeoutError)
        assert isinstance(caught.value.__cause__, ServerSelectionTimeoutError)
        assert "server selection timeout" in str(caught.value).lower()
        assert "Check that the server is running" in caught.value.beanie_hint
    finally:
        await unreachable_client.close()

    async with scratch_database("odm_init_recover") as live_database:
        await init_beanie(database=live_database, document_models=[Note])
        saved = await Note(title="recovered").insert()
        loaded = await Note.get(saved.id)
        assert loaded is not None
        assert loaded.title == "recovered"
