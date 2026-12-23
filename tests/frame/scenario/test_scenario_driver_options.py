"""Driver options forwarding on Frame to_list() and explain() (FC-32, BT-152)."""

from __future__ import annotations

from typing import Any

import pytest
from pymongo import monitoring
from pymongo.errors import OperationFailure

from beanie import Document
from beanie.exceptions import BeanieError
from beanie.queries import Frame
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.scenario


class CatalogItem(Document):
    name: str
    price: float

    class Settings:
        indexes = ["price"]
        use_cache = True


class CommandLog(monitoring.CommandListener):
    """Records `aggregate` and `explain` commands sent to MongoDB."""

    def __init__(self) -> None:
        self.aggregates: list[dict[str, Any]] = []
        self.explains: list[dict[str, Any]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "aggregate":
            self.aggregates.append(dict(event.command))
        elif event.command_name == "explain":
            self.explains.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        return None

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        return None


async def test_frame_forwards_options_on_to_list_and_explain_and_bypasses_cache():
    """FC-32: collation, hint, maxTimeMS, allowDiskUse reach MongoDB; ignore_cache bypasses cache."""
    log = CommandLog()
    async with scratch_database("fc32_options", listeners=[log]) as scratch:
        await init_on(scratch, CatalogItem)
        await CatalogItem(name="Apple", price=1.5).insert()
        await CatalogItem(name="banana", price=2.5).insert()

        collation = {"locale": "en", "strength": 2}
        # Prime cache, then mutate directly in MongoDB to verify ignore_cache=True.
        cached_frame = (
            CatalogItem.find()
            .frame(collation=collation)
            .filter(CatalogItem.name == "apple")
        )
        initial = await cached_frame.to_list()
        assert len(initial) == 1
        assert initial[0]["price"] == 1.5

        await CatalogItem.get_pymongo_collection().update_one(
            {"name": "Apple"}, {"$set": {"price": 9.99}}
        )
        still_cached = await cached_frame.to_list()
        assert still_cached[0]["price"] == 1.5

        log.aggregates.clear()
        log.explains.clear()

        frame = (
            CatalogItem.find()
            .frame(
                collation=collation,
                hint="price_1",
                maxTimeMS=5000,
                allowDiskUse=True,
                ignore_cache=True,
            )
            .filter(CatalogItem.name == "apple")
        )

        rows = await frame.to_list()
        assert len(rows) == 1
        assert rows[0]["name"] == "Apple"
        assert rows[0]["price"] == 9.99

        assert len(log.aggregates) == 1
        agg_cmd = log.aggregates[0]
        assert agg_cmd["collation"] == collation
        assert agg_cmd["hint"] == "price_1"
        assert agg_cmd["maxTimeMS"] == 5000
        assert agg_cmd["allowDiskUse"] is True

        plan = await frame.explain(verbosity="executionStats")
        assert "executionStats" in plan

        assert len(log.explains) == 1
        explained_agg = log.explains[0]["explain"]
        assert explained_agg["collation"] == collation
        assert explained_agg["hint"] == "price_1"
        assert explained_agg["maxTimeMS"] == 5000


async def test_direct_frame_max_time_ms_forwards_on_explain_and_enforces_server_validation():
    """BT-152: Frame(..., maxTimeMS=...).explain() forwards maxTimeMS identically to find(max_time_ms=...)."""
    log = CommandLog()
    async with scratch_database("fc32_direct", listeners=[log]) as scratch:
        await init_on(scratch, CatalogItem)
        await CatalogItem(name="Apple", price=1.5).insert()

        await Frame(CatalogItem, maxTimeMS=5000).explain()
        await CatalogItem.find(max_time_ms=5000).frame().explain()
        await (
            CatalogItem.find(max_time_ms=2000).frame(maxTimeMS=5000).explain()
        )

        assert len(log.explains) == 3
        for explain_cmd in log.explains:
            assert explain_cmd["explain"]["maxTimeMS"] == 5000

        with pytest.raises(BeanieError) as error:
            await Frame(CatalogItem, maxTimeMS=-1).explain()
        assert isinstance(error.value, OperationFailure)
        assert isinstance(error.value.__cause__, OperationFailure)
        assert "maxtimems" in str(error.value.__cause__).lower()
        assert error.value.beanie_hint
