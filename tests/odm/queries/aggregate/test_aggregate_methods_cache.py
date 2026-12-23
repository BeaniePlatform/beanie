"""`sum()`, `avg()`, `min()`, and `max()` preserve `ignore_cache=True` from the
source find query unless the call explicitly passes `ignore_cache=False`."""

import pytest

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature

CASES = [
    ("sum", 30.0, 120.0),
    ("avg", 15.0, 30.0),
    ("min", 10.0, 5.0),
    ("max", 20.0, 85.0),
]


class Metric(Document):
    group: str
    value: float

    class Settings:
        use_cache = True


@pytest.fixture
async def database():
    async with init(Metric) as database:
        await Metric.insert_many(
            [
                Metric(group="cpu", value=10.0),
                Metric(group="cpu", value=20.0),
            ]
        )
        yield database


@pytest.mark.parametrize("method_name, initial, updated", CASES)
async def test_scalar_method_preserves_query_ignore_cache_true(
    database, method_name, initial, updated
):
    first = await getattr(Metric.find(Metric.group == "cpu"), method_name)(
        Metric.value
    )
    assert first == initial

    # Insert directly via PyMongo to leave the Beanie query cache populated.
    collection = database.client[database.name][
        Metric.beanie_model.collection_name
    ]
    await collection.insert_many(
        [
            {"group": "cpu", "value": 5.0},
            {"group": "cpu", "value": 85.0},
        ]
    )

    cached = await getattr(Metric.find(Metric.group == "cpu"), method_name)(
        Metric.value
    )
    assert cached == initial

    fresh = await getattr(
        Metric.find(Metric.group == "cpu", ignore_cache=True), method_name
    )(Metric.value)
    assert fresh == updated

    explicit_false = await getattr(
        Metric.find(Metric.group == "cpu", ignore_cache=True), method_name
    )(Metric.value, ignore_cache=False)
    assert explicit_false == initial
