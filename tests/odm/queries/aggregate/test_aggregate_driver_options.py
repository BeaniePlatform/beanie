"""Typed driver options `allow_disk_use` and `batch_size` on `aggregate()` and
`frame()` are translated to MongoDB's `allowDiskUse` and `batchSize` before the
aggregate command is sent."""

from typing import Any

import pytest
from pymongo import monitoring

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Sale(Document):
    region: str
    amount: int


class AggregateCapture(monitoring.CommandListener):
    """Records aggregate commands sent to the test database."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.commands: list[dict[str, Any]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "aggregate"
        ):
            self.commands.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


capture = AggregateCapture()
monitoring.register(capture)


@pytest.fixture
async def sales():
    async with init(Sale) as database:
        capture.database = database.name
        await Sale.insert_many(
            [
                Sale(region="north", amount=10),
                Sale(region="north", amount=20),
                Sale(region="south", amount=30),
            ]
        )
        capture.commands.clear()
        yield database


async def test_model_aggregate_translates_allow_disk_use_and_batch_size(sales):
    rows = await Sale.aggregate(
        [{"$match": {}}], allow_disk_use=True, batch_size=2
    ).to_list()

    assert len(rows) == 3
    assert len(capture.commands) == 1
    sent = capture.commands[0]
    assert sent["allowDiskUse"] is True
    assert sent["cursor"]["batchSize"] == 2
    assert "allow_disk_use" not in sent
    assert "batch_size" not in sent


async def test_find_aggregate_translates_allow_disk_use_and_batch_size(sales):
    rows = (
        await Sale.find(Sale.region == "north")
        .aggregate(
            [{"$project": {"_id": 0, "amount": 1}}],
            allow_disk_use=True,
            batch_size=1,
        )
        .to_list()
    )

    assert sorted(row["amount"] for row in rows) == [10, 20]
    assert len(capture.commands) == 1
    sent = capture.commands[0]
    assert sent["allowDiskUse"] is True
    assert sent["cursor"]["batchSize"] == 1
    assert "allow_disk_use" not in sent
    assert "batch_size" not in sent


async def test_frame_translates_allow_disk_use_and_batch_size(sales):
    rows = await Sale.find().frame(allow_disk_use=True, batch_size=2).to_list()

    assert len(rows) == 3
    assert len(capture.commands) == 1
    sent = capture.commands[0]
    assert sent["allowDiskUse"] is True
    assert sent["cursor"]["batchSize"] == 2
    assert "allow_disk_use" not in sent
    assert "batch_size" not in sent


async def test_aggregate_drops_cursor_only_option_no_cursor_timeout(sales):
    rows = await Sale.aggregate(
        [{"$match": {}}], no_cursor_timeout=True
    ).to_list()

    assert len(rows) == 3
    assert len(capture.commands) == 1
    sent = capture.commands[0]
    assert "no_cursor_timeout" not in sent
    assert "noCursorTimeout" not in sent
