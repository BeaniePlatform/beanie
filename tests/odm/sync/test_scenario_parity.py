"""Scenario test for async ODM vs beanie.sync parity on soft-delete and
revision conflict lifecycle (odm-core.md ODM-69)."""

import asyncio
from typing import Any

import pytest
from pymongo import AsyncMongoClient

from beanie import Document
from beanie.exceptions import RevisionConflictError
from beanie.sync import run, stop
from beanie.testing import reset
from tests.support.database import init_on, server_dsn, unique_database_name

pytestmark = pytest.mark.scenario


class TrackedItem(Document):
    label: str
    quantity: int

    class Settings:
        use_soft_delete = True
        use_revision = True


async def _run_async_sequence(db_name: str) -> dict[str, Any]:
    client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    try:
        await init_on(client[db_name], TrackedItem)
        item = await TrackedItem(label="alpha", quantity=1).insert()
        stale = await TrackedItem.get(item.id)
        assert stale is not None

        item.quantity = 2
        await item.save()

        stale.quantity = 3
        with pytest.raises(RevisionConflictError) as caught:
            await stale.save()
        conflict_type = type(caught.value)
        conflict_hint = caught.value.beanie_hint

        found_live = await TrackedItem.find(
            TrackedItem.label == "alpha"
        ).to_list()
        live_qty = [row.quantity for row in found_live]

        await item.delete()
        count_after_delete = await TrackedItem.count()
        count_with_deleted = await TrackedItem.find(with_deleted=True).count()

        await item.restore()
        count_after_restore = await TrackedItem.count()
        reloaded = await TrackedItem.get(item.id)
        assert reloaded is not None

        return {
            "conflict_type": conflict_type,
            "conflict_hint": conflict_hint,
            "live_qty": live_qty,
            "count_after_delete": count_after_delete,
            "count_with_deleted": count_with_deleted,
            "count_after_restore": count_after_restore,
            "restored_qty": reloaded.quantity,
        }
    finally:
        await client.drop_database(db_name)
        await client.close()
        reset()


def _run_sync_sequence(db_name: str) -> dict[str, Any]:
    client: AsyncMongoClient[Any] | None = None
    try:

        async def _connect() -> AsyncMongoClient[Any]:
            conn: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
            await init_on(conn[db_name], TrackedItem)
            return conn

        client = run(_connect())
        item = run(TrackedItem(label="alpha", quantity=1).insert())
        stale = run(TrackedItem.get(item.id))
        assert stale is not None

        item.quantity = 2
        run(item.save())

        stale.quantity = 3
        with pytest.raises(RevisionConflictError) as caught:
            run(stale.save())
        conflict_type = type(caught.value)
        conflict_hint = caught.value.beanie_hint

        found_live = run(
            TrackedItem.find(TrackedItem.label == "alpha").to_list()
        )
        live_qty = [row.quantity for row in found_live]

        run(item.delete())
        count_after_delete = run(TrackedItem.count())
        count_with_deleted = run(TrackedItem.find(with_deleted=True).count())

        run(item.restore())
        count_after_restore = run(TrackedItem.count())
        reloaded = run(TrackedItem.get(item.id))
        assert reloaded is not None

        return {
            "conflict_type": conflict_type,
            "conflict_hint": conflict_hint,
            "live_qty": live_qty,
            "count_after_delete": count_after_delete,
            "count_with_deleted": count_with_deleted,
            "count_after_restore": count_after_restore,
            "restored_qty": reloaded.quantity,
        }
    finally:
        if client is not None:
            try:
                run(client.drop_database(db_name))
            finally:
                run(client.close())
        stop()
        reset()


def test_async_and_sync_bridge_parity_for_soft_delete_and_revision() -> None:
    async_result = asyncio.run(
        _run_async_sequence(unique_database_name("odm_parity_async"))
    )
    sync_result = _run_sync_sequence(unique_database_name("odm_parity_sync"))

    assert async_result == sync_result
    assert async_result["conflict_type"] is RevisionConflictError
    assert "ignore_revision=True" in async_result["conflict_hint"]
    assert async_result["live_qty"] == [2]
    assert async_result["count_after_delete"] == 0
    assert async_result["count_with_deleted"] == 1
    assert async_result["count_after_restore"] == 1
    assert async_result["restored_qty"] == 2
