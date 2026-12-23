"""Feature tests for the statistics of a field: big integers, long decimals and one sample."""

from __future__ import annotations

from typing import Any

import pytest
from bson import Decimal128, Int64
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin._field_stats import compute_stats
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Big(Document):
    n: Any = None

    class Settings:
        name = "big"


class Fine(Document):
    n: Any = None

    class Settings:
        name = "fine"


class Many(Document):
    kind: str | None = None
    other: int | None = None

    class Settings:
        name = "many"


class Small(Document):
    n: Any = None

    class Settings:
        name = "small"


async def _service(
    db: AsyncDatabase[Any], model: type[Document]
) -> DataService:
    await init_on(db, model)
    return DataService(
        db,
        Policy(mode=Mode.FULL),
        models={model.beanie_model.collection_name: model},
    )


def _counted(stats: dict[str, Any]) -> int:
    return sum(bucket["count"] for bucket in stats["spread"]["histogram"])


async def test_longs_near_the_top_of_the_range_all_land_in_the_histogram(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["big"].insert_many(
        [{"n": Int64(2**63 - 1 - i)} for i in range(3)]
    )
    stats = await compute_stats(await _service(scratch_db, Big), "big", "n")
    assert _counted(stats) == 3


async def test_decimals_with_a_long_mantissa_all_land_in_the_histogram(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["fine"].insert_many(
        [
            {"n": Decimal128("0.10000000000000000000000000000001")},
            {"n": Decimal128("0.2")},
        ]
    )
    stats = await compute_stats(await _service(scratch_db, Fine), "fine", "n")
    assert _counted(stats) == 2


async def test_the_three_figures_of_a_sampled_field_come_from_one_sample(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["many"].insert_many(
        [{"kind": f"k{i % 5}"} if i % 2 else {"other": i} for i in range(2000)]
    )
    stats = await compute_stats(
        await _service(scratch_db, Many),
        "many",
        "kind",
        sample_above=10,
        sample_size=1000,
    )
    assert stats["sampled"] is True
    with_value = sum(m["n"] for m in stats["mix"] if m["type"] == "string")
    # five values only: the common values hold every text of the sample
    texts = sum(v["n"] for v in stats["common"] if v["cell"].type == "string")
    assert texts == with_value


async def test_plain_integers_keep_their_own_first_boundary(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["small"].insert_many([{"n": i} for i in range(1, 11)])
    stats = await compute_stats(
        await _service(scratch_db, Small), "small", "n"
    )
    histogram = stats["spread"]["histogram"]
    assert histogram[0]["label"].startswith("1 to ")
    assert _counted(stats) == 10
    chart_html = str(stats["spread"]["histogram_chart"])
    assert "data-beanie-chart" in chart_html
    assert "<svg" in chart_html
