"""Contract tests: `save()` is refused loudly on time-series documents
(both new and existing, async and via `beanie.sync.run`) with hint `use insert()`."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pymongo import AsyncMongoClient

from beanie import Document
from beanie.exceptions import BeanieError, NotSupportedError
from beanie.settings import Granularity, TimeSeriesConfig
from beanie.sync import run, stop
from tests.support.database import (
    init,
    init_on,
    server_dsn,
    unique_database_name,
)

pytestmark = pytest.mark.contract


class SensorReading(Document):
    ts: datetime
    sensor: str
    value: float

    class Settings:
        timeseries = TimeSeriesConfig(
            time_field="ts",
            meta_field="sensor",
            granularity=Granularity.MINUTES,
        )


async def test_save_on_a_new_time_series_document_is_refused_with_hint():
    async with init(SensorReading):
        reading = SensorReading(
            ts=datetime.now(UTC),
            sensor="s1",
            value=1.5,
        )
        with pytest.raises(NotSupportedError) as caught:
            await reading.save()

        error = caught.value
        assert isinstance(error, BeanieError)
        assert "save()" in str(error)
        assert "SensorReading" in str(error)
        assert (
            "time-series" in str(error).lower()
            or "time series" in str(error).lower()
        )
        assert error.beanie_hint == "Use insert()."
        assert await SensorReading.count() == 0


async def test_save_on_an_existing_time_series_document_is_refused_with_hint():
    async with init(SensorReading):
        reading = await SensorReading(
            ts=datetime.now(UTC),
            sensor="s1",
            value=1.5,
        ).insert()
        reading.value = 9.0

        with pytest.raises(NotSupportedError) as caught:
            await reading.save()

        error = caught.value
        assert isinstance(error, BeanieError)
        assert "save()" in str(error)
        assert "SensorReading" in str(error)
        assert error.beanie_hint == "Use insert()."
        stored = await SensorReading.find_all().to_list()
        assert len(stored) == 1
        assert stored[0].value == pytest.approx(1.5)


async def _connect_sync_reading(db_name: str) -> AsyncMongoClient[Any]:
    client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    await init_on(client[db_name], SensorReading)
    return client


def test_save_on_a_time_series_document_through_sync_bridge_is_refused_with_hint():
    db_name = unique_database_name("ts_save_sync")
    client: AsyncMongoClient[Any] | None = None
    try:
        client = run(_connect_sync_reading(db_name))
        reading = SensorReading(
            ts=datetime.now(UTC),
            sensor="s1",
            value=2.5,
        )
        with pytest.raises(NotSupportedError) as caught:
            run(reading.save())

        error = caught.value
        assert isinstance(error, BeanieError)
        assert "save()" in str(error)
        assert error.beanie_hint == "Use insert()."
        assert run(SensorReading.count()) == 0
    finally:
        if client is not None:
            run(client.drop_database(db_name))
            run(client.close())
        stop()
