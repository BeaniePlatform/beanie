"""A bulk writer chooses between one client bulk write and per-collection
batches according to the effective write concern of the collections it writes
to (database write concern overrides client write concern)."""

from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.write_concern import WriteConcern

from beanie import Document
from beanie.bulk import BulkWriter
from tests.support.bulk_writer import WriteCommandLog
from tests.support.database import (
    init_on,
    require_server_version,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class QuietRecord(Document):
    label: str = "quiet"


async def test_unacknowledged_database_sends_per_collection_request() -> None:
    log = WriteCommandLog()
    db_name = unique_database_name("wc_unack")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(server_dsn(), event_listeners=[log]) as client:
        try:
            await require_server_version(client, (8, 0))
            quiet_db: AsyncDatabase[Any] = client[db_name].with_options(
                write_concern=WriteConcern(w=0)
            )
            await init_on(quiet_db, QuietRecord, skip_search_indexes=True)
            async with BulkWriter() as writer:
                await QuietRecord.insert_one(QuietRecord(), bulk_writer=writer)
            assert log.kinds() == ["a request for a collection"]
        finally:
            await client.drop_database(db_name)


async def test_acknowledged_database_on_quiet_client_sends_one_request() -> (
    None
):
    log = WriteCommandLog()
    db_name = unique_database_name("wc_ack")
    quiet_client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), w=0, event_listeners=[log]
    ) as quiet_client:
        try:
            await require_server_version(quiet_client, (8, 0))
            ack_db: AsyncDatabase[Any] = quiet_client[db_name].with_options(
                write_concern=WriteConcern(w=1)
            )
            await init_on(ack_db, QuietRecord, skip_search_indexes=True)
            writer = BulkWriter()
            await QuietRecord.insert_one(QuietRecord(), bulk_writer=writer)
            result = await writer.commit()
            assert log.kinds() == ["one request"]
            assert result.acknowledged is True
            assert result.inserted_count == 1
        finally:
            await quiet_client.drop_database(db_name)
