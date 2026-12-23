"""Write cost checking and index-name listing for the cost gate.

The plan of a write filter shows whether the server scans the whole collection
or uses an index. Writes report cost (including dry runs), policies can refuse
full scans above `max_scan_docs`, and `index_names` tolerates unauthorized
`listIndexes` while propagating other server errors.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import PolicyError
from beanie.platform.access._cost_gate import index_names
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import (
    init_on,
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature


class Event(Document):
    kind: str = ""
    n: int = 0

    class Settings:
        name = "events"


class Item(Document):
    n: int = 0

    class Settings:
        name = "items"


class Tiny(Document):
    n: int = 0

    class Settings:
        name = "tiny"


@pytest.fixture
async def events_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_write_cost") as db:
        await init_on(db, Event, Tiny)
        await db["events"].insert_many(
            [{"kind": f"k{i % 5}", "n": i} for i in range(300)]
        )
        await db["events"].create_index("kind")
        yield db


def _service(db: AsyncDatabase[Any], **options: Any) -> DataService:
    return DataService(
        db,
        Policy(mode=Mode.FULL, **options),
        models={"events": Event, "tiny": Tiny},
    )


async def test_indexed_update_reports_index_scan(
    events_db: AsyncDatabase[Any],
) -> None:
    result = await _service(events_db, scan_warn_docs=100).update(
        "events",
        {"kind": "k1"},
        {"$set": {"x": 1}},
        many=True,
        dry_run=True,
    )
    assert result.cost is not None
    assert result.cost.scan == "index"
    assert not result.cost.expensive
    assert result.cost.warnings == ()


async def test_unindexed_update_warns_and_names_indexes(
    events_db: AsyncDatabase[Any],
) -> None:
    result = await _service(events_db, scan_warn_docs=100).update(
        "events", {"n": 7}, {"$set": {"x": 1}}, dry_run=True
    )
    assert result.cost is not None
    assert result.cost.scan == "collection"
    assert result.cost.expensive
    (warning,) = result.cost.warnings
    assert "300" in warning
    assert "kind_1" in warning


async def test_delete_reports_cost(events_db: AsyncDatabase[Any]) -> None:
    box = _service(events_db, scan_warn_docs=100)
    indexed = await box.delete(
        "events", {"kind": "k1"}, many=True, dry_run=True
    )
    scanned = await box.delete("events", {"n": 7}, dry_run=True)
    assert indexed.cost is not None
    assert indexed.cost.scan == "index"
    assert scanned.cost is not None
    assert scanned.cost.expensive


async def test_real_write_reports_cost(events_db: AsyncDatabase[Any]) -> None:
    result = await _service(events_db, scan_warn_docs=100).update(
        "events", {"n": 7}, {"$set": {"x": 1}}
    )
    assert result.affected == 1
    assert result.cost is not None
    assert result.cost.scan == "collection"


async def test_policy_can_refuse_full_scan_for_update(
    events_db: AsyncDatabase[Any],
) -> None:
    box = _service(events_db, scan_warn_docs=100, max_scan_docs=200)
    with pytest.raises(PolicyError, match="reads all 300") as caught:
        await box.update("events", {"n": 7}, {"$set": {"x": 1}})
    assert "kind_1" in (caught.value.beanie_hint or "")
    assert await events_db["events"].count_documents({"x": 1}) == 0


async def test_policy_can_refuse_full_scan_for_delete(
    events_db: AsyncDatabase[Any],
) -> None:
    box = _service(events_db, scan_warn_docs=100, max_scan_docs=200)
    with pytest.raises(PolicyError, match="reads all 300") as caught:
        await box.delete("events", {"n": 7})
    assert "kind_1" in (caught.value.beanie_hint or "")
    assert await events_db["events"].count_documents({}) == 300


async def test_dry_run_refuses_full_scan_the_same_way(
    events_db: AsyncDatabase[Any],
) -> None:
    box = _service(events_db, scan_warn_docs=100, max_scan_docs=200)
    with pytest.raises(PolicyError, match="reads all 300") as caught:
        await box.delete("events", {"n": 7}, dry_run=True)
    assert "kind_1" in (caught.value.beanie_hint or "")


async def test_indexed_write_passes_under_full_scan_policy(
    events_db: AsyncDatabase[Any],
) -> None:
    box = _service(events_db, scan_warn_docs=100, max_scan_docs=200)
    result = await box.update(
        "events", {"kind": "k1"}, {"$set": {"x": 1}}, many=True
    )
    assert result.affected == 60
    assert result.cost is not None
    assert result.cost.scan == "index"


async def test_small_collection_is_never_refused() -> None:
    async with scratch_database("acc_write_tiny") as db:
        await init_on(db, Event, Tiny)
        await db["tiny"].insert_many([{"n": i} for i in range(5)])
        box = _service(db, scan_warn_docs=100, max_scan_docs=200)
        result = await box.delete("tiny", {"n": 3})
        assert result.affected == 1


async def test_empty_filter_keeps_its_own_message(
    events_db: AsyncDatabase[Any],
) -> None:
    box = _service(events_db, scan_warn_docs=100, max_scan_docs=200)
    with pytest.raises(PolicyError, match="empty filter") as caught:
        await box.delete("events", {}, many=True)
    assert caught.value.beanie_hint


async def test_insert_has_no_cost(events_db: AsyncDatabase[Any]) -> None:
    result = await _service(events_db).insert("events", [{"n": 1}])
    assert result.cost is None


# ----------------------------------------------------------- index_names


async def test_index_names_lists_collection_indexes(
    events_db: AsyncDatabase[Any],
) -> None:
    assert await index_names(Event) == ("_id_", "kind_1")


async def test_index_names_returns_empty_when_list_indexes_is_unauthorized() -> (
    None
):
    name = unique_database_name("acc_idx_unauth")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await init_on(db, Item)
            await db["items"].insert_one({"n": 1})
            async with failpoint(
                client,
                data={"failCommands": ["listIndexes"], "errorCode": 13},
            ):
                assert await index_names(Item) == ()
        finally:
            await client.drop_database(name)


async def test_index_names_propagates_other_server_errors() -> None:
    name = unique_database_name("acc_idx_err")
    client: AsyncMongoClient[Any]
    async with AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    ) as client:
        db: AsyncDatabase[Any] = client[name]
        try:
            await init_on(db, Item)
            await db["items"].insert_one({"n": 1})
            async with failpoint(
                client,
                data={"failCommands": ["listIndexes"], "errorCode": 8000},
            ):
                with pytest.raises(OperationFailure) as caught:
                    await index_names(Item)
                assert caught.value.code == 8000
        finally:
            await client.drop_database(name)
