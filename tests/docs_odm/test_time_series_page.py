"""docs/odm/time-series.md accurately states that `save()` is refused on
time-series documents (both new and existing) and directs users to `insert()`."""

from datetime import UTC, datetime

import pytest

from beanie import Document
from beanie.exceptions import NotSupportedError
from beanie.settings import Granularity, TimeSeriesConfig
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario

PAGE = REPOSITORY / "docs" / "odm" / "time-series.md"


class Reading(Document):
    ts: datetime
    sensor: str
    value: float

    class Settings:
        timeseries = TimeSeriesConfig(
            time_field="ts",
            meta_field="sensor",
            granularity=Granularity.MINUTES,
            expire_after_seconds=86400,
        )


def _page_text() -> str:
    return " ".join(PAGE.read_text(encoding="utf8").split())


async def test_time_series_docs_match_save_refusal():
    async with init(Reading):
        fresh = Reading(
            ts=datetime.now(UTC),
            sensor="s1",
            value=1.0,
        )
        with pytest.raises(NotSupportedError) as fresh_error:
            await fresh.save()
        assert fresh_error.value.beanie_hint == "Use insert()."

        stored = await fresh.insert()
        stored.value = 2.0
        with pytest.raises(NotSupportedError) as stored_error:
            await stored.save()
        assert stored_error.value.beanie_hint == "Use insert()."

    text = _page_text()
    assert "`save()` is refused" in text
    assert "NotSupportedError" in text
    assert "`insert()`" in text
    assert (
        "On MongoDB 8.0, `save()` on an existing document raises `OperationFailure`"
        not in text
    )
    assert "Beanie does not refuse a write on a time series model" not in text
