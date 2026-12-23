"""Feature tests for atomic migration log writes inside MongoDB transactions."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure

from beanie import Document
from beanie.migrations import free_fall_migration
from beanie.migrations._database import MigrationContext
from beanie.migrations._models import MigrationLog
from beanie.migrations._runner import MigrationNode
from tests.support.database import (
    init_on,
    require_replica_set,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = [pytest.mark.feature, pytest.mark.replica_set]

COLLECTION = "log_tx_items"
LOG_COLLECTION = "migrations_log"


class LedgerItem(Document):
    amount: int

    class Settings:
        name = COLLECTION


@pytest.fixture
async def context() -> AsyncIterator[MigrationContext]:
    db_name = unique_database_name("log_tx")
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    )
    try:
        await require_replica_set(client)
        database = client[db_name]
        await init_on(database, MigrationLog, LedgerItem)
        yield MigrationContext(client=client, database=database)
    finally:
        await client.drop_database(db_name)
        await client.close()


def _node(
    context: MigrationContext,
    name: str = "m1.py",
    forward: type | None = None,
    backward: type | None = None,
    prev: MigrationNode | None = None,
) -> MigrationNode:
    return MigrationNode(
        name=name,
        context=context,
        forward_class=forward,
        backward_class=backward,
        prev_migration=prev,
    )


async def test_failing_log_write_rolls_the_data_back(
    context: MigrationContext,
) -> None:
    class Forward:
        @free_fall_migration(document_models=[LedgerItem])
        async def insert_item(self, session: Any) -> None:
            await LedgerItem(amount=1).insert(session=session)

    node = _node(context, forward=Forward)
    async with failpoint(
        context.client,
        mode={"skip": 1},
        data={"failCommands": ["insert"], "errorCode": 2},
    ):
        with pytest.raises(OperationFailure) as caught:
            await node.run_forward(
                allow_index_dropping=False, use_transaction=True
            )
    assert caught.value.code == 2
    assert await context.database[COLLECTION].count_documents({}) == 0
    assert await context.database[LOG_COLLECTION].count_documents({}) == 0


async def test_the_log_is_written_in_the_migration_transaction(
    context: MigrationContext,
) -> None:
    uncommitted_logs: list[int] = []

    class Forward:
        @free_fall_migration(document_models=[LedgerItem])
        async def insert_item(self, session: Any) -> None:
            await LedgerItem(amount=1).insert(session=session)
            uncommitted_logs.append(
                await context.database[LOG_COLLECTION].count_documents({})
            )

    node = _node(context, forward=Forward)
    await node.run_forward(allow_index_dropping=False, use_transaction=True)
    assert uncommitted_logs == [0]
    items = [
        row["amount"]
        async for row in context.database[COLLECTION].find({}).sort("_id")
    ]
    assert items == [1]
    logs = [
        (row["name"], row["is_current"])
        async for row in context.database[LOG_COLLECTION].find({}).sort("_id")
    ]
    assert logs == [("m1.py", True)]


async def test_a_failing_migration_writes_no_log(
    context: MigrationContext,
) -> None:
    class Forward:
        @free_fall_migration(document_models=[LedgerItem])
        async def fail_after_insert(self, session: Any) -> None:
            await LedgerItem(amount=1).insert(session=session)
            raise RuntimeError("migration failed")

    node = _node(context, forward=Forward)
    with pytest.raises(RuntimeError, match="migration failed"):
        await node.run_forward(
            allow_index_dropping=False, use_transaction=True
        )
    assert await context.database[COLLECTION].count_documents({}) == 0
    assert await context.database[LOG_COLLECTION].count_documents({}) == 0


async def test_backward_logs_the_previous_node_in_the_transaction(
    context: MigrationContext,
) -> None:
    await LedgerItem(amount=10).insert()
    prev = _node(context, "m0.py")
    node = _node(context, "m1.py", prev=prev)
    await prev.update_current_migration()
    await node.update_current_migration()

    class Backward:
        @free_fall_migration(document_models=[LedgerItem])
        async def revert_amount(self, session: Any) -> None:
            await LedgerItem.find_all(session=session).update(
                {"$set": {"amount": 5}}
            )

    node.backward_class = Backward
    async with failpoint(
        context.client,
        mode={"times": 1},
        data={"failCommands": ["insert"], "errorCode": 2},
    ):
        with pytest.raises(OperationFailure) as caught:
            await node.run_backward(
                allow_index_dropping=False, use_transaction=True
            )
    assert caught.value.code == 2

    current = await context.database[LOG_COLLECTION].find_one(
        {"is_current": True}
    )
    assert current is not None
    assert current["name"] == "m1.py"
    item = await context.database[COLLECTION].find_one({})
    assert item is not None
    assert item["amount"] == 10


async def test_one_current_after_each_write(context: MigrationContext) -> None:
    first, second = _node(context, "a.py"), _node(context, "b.py")
    await first.update_current_migration()
    await second.update_current_migration()
    await first.update_current_migration()
    current = [
        row["name"]
        async for row in context.database[LOG_COLLECTION].find(
            {"is_current": True}
        )
    ]
    assert current == ["a.py"]
    assert await context.database[LOG_COLLECTION].count_documents({}) == 3


async def test_a_crash_between_the_two_log_writes_keeps_the_newest(
    context: MigrationContext, tmp_path: Path
) -> None:
    """If a run stops after the new entry is written but before the old
    ones are cleared, two entries are current; the newest one wins."""
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text(
            "class Forward:\n    pass\n", encoding="utf-8"
        )
    await context.database[LOG_COLLECTION].insert_one(
        {"is_current": True, "name": "a.py"}
    )
    await context.database[LOG_COLLECTION].insert_one(
        {"is_current": True, "name": "b.py"}
    )
    start = await MigrationNode.build(tmp_path, context)
    assert start.name == "b.py"
