"""Feature tests for reading documents from a collection via DocumentScan:
sampling strategies, bounds, read-only behavior, timeouts, and options."""

import pytest
from pymongo import AsyncMongoClient, monitoring

from beanie.exceptions import SampleOptionsError
from beanie.platform.introspection import _sampler as sampler
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature


class CommandRecorder(monitoring.CommandListener):
    def __init__(self) -> None:
        self.commands: list[tuple[str, dict]] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        self.commands.append((event.command_name, dict(event.command)))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        return None

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        return None


async def read_scan(collection, **options):
    scan = sampler.DocumentScan(collection, sampler.SampleOptions(**options))
    docs = [doc async for doc in scan]
    return scan, docs


async def make_collection(database, name, docs=None):
    if not docs:
        await database.create_collection(name)
    collection = database[name]
    if docs:
        await collection.insert_many(docs)
    return collection


# ------------------------------------------------------------------ options


def test_default_options():
    options = sampler.SampleOptions()
    assert options.strategy == "sample"
    assert options.size == 1000
    assert options.max_documents is None
    assert options.max_time_ms > 0


@pytest.mark.parametrize(
    "kwargs, expected_error, expected_hint",
    [
        (
            {"strategy": "everything"},
            "invalid strategy 'everything'",
            'SampleOptions(strategy="recent")',
        ),
        (
            {"size": 0},
            "size must be at least 1, got 0",
            "SampleOptions(size=100)",
        ),
        (
            {"size": -5},
            "size must be at least 1, got -5",
            "SampleOptions(size=100)",
        ),
        (
            {"max_documents": 0},
            "max_documents must be at least 1, got 0",
            "SampleOptions(max_documents=10000)",
        ),
        (
            {"max_time_ms": 0},
            "max_time_ms must be at least 1, got 0",
            "SampleOptions(max_time_ms=5000)",
        ),
        (
            {"batch_size": 0},
            "batch_size must be at least 1, got 0",
            "SampleOptions(batch_size=500)",
        ),
    ],
)
def test_invalid_options_are_rejected(kwargs, expected_error, expected_hint):
    with pytest.raises(SampleOptionsError) as caught:
        sampler.SampleOptions(**kwargs)
    assert expected_error in str(caught.value)
    assert expected_hint in caught.value.beanie_hint


def test_parse_strategy_accepts_known_and_rejects_unknown():
    assert sampler.parse_strategy("recent") == "recent"
    with pytest.raises(SampleOptionsError) as caught:
        sampler.parse_strategy("random")
    assert "invalid strategy 'random'" in str(caught.value)
    assert 'SampleOptions(strategy="recent")' in caught.value.beanie_hint


# --------------------------------------------------------- real collections


async def test_full_reads_every_document():
    async with scratch_database("samp") as database:
        collection = await make_collection(
            database, "full", [{"_id": i, "value": i} for i in range(25)]
        )
        scan, docs = await read_scan(collection, strategy="full")
        assert sorted(d["_id"] for d in docs) == list(range(25))
        assert scan.exhausted is True
        assert scan.stats.sampled == 25
        assert scan.stats.estimated_total == 25
        assert scan.stats.strategy == "full"


async def test_full_stops_at_max_documents():
    async with scratch_database("samp") as database:
        collection = await make_collection(
            database, "bounded", [{"_id": i} for i in range(25)]
        )
        scan, docs = await read_scan(
            collection, strategy="full", max_documents=10
        )
        assert len(docs) == 10
        assert scan.exhausted is False
        assert scan.stats.sampled == 10
        assert any("max_documents" in note for note in scan.notes)


async def test_bound_equal_to_collection_size_is_still_exhausted():
    async with scratch_database("samp") as database:
        collection = await make_collection(
            database, "exact", [{"_id": i} for i in range(5)]
        )
        scan, docs = await read_scan(
            collection, strategy="full", max_documents=5
        )
        assert len(docs) == 5
        assert scan.exhausted is True
        assert scan.notes == ()


async def test_sample_returns_the_requested_number_of_distinct_documents():
    async with scratch_database("samp") as database:
        collection = await make_collection(
            database, "sampled", [{"_id": i} for i in range(200)]
        )
        scan, docs = await read_scan(collection, strategy="sample", size=20)
        ids = [d["_id"] for d in docs]
        assert len(ids) == 20
        assert len(set(ids)) == 20
        assert scan.exhausted is False
        assert scan.stats.sampled == 20
        assert scan.stats.strategy == "sample"
        assert scan.stats.estimated_total == 200


async def test_sample_larger_than_the_collection_reads_everything():
    async with scratch_database("samp") as database:
        collection = await make_collection(
            database, "small", [{"_id": i} for i in range(7)]
        )
        scan, docs = await read_scan(collection, strategy="sample", size=1000)
        assert sorted(d["_id"] for d in docs) == list(range(7))
        assert scan.exhausted is True


async def test_head_reads_in_natural_order():
    async with scratch_database("samp") as database:
        collection = await make_collection(
            database, "head", [{"_id": i} for i in range(30)]
        )
        scan, docs = await read_scan(collection, strategy="head", size=5)
        assert [d["_id"] for d in docs] == [0, 1, 2, 3, 4]
        assert scan.exhausted is False


async def test_recent_reads_the_highest_ids_first():
    async with scratch_database("samp") as database:
        collection = await make_collection(
            database, "recent", [{"_id": i} for i in range(30)]
        )
        scan, docs = await read_scan(collection, strategy="recent", size=5)
        assert [d["_id"] for d in docs] == [29, 28, 27, 26, 25]
        assert scan.exhausted is False


@pytest.mark.parametrize("strategy", ["sample", "head", "recent", "full"])
async def test_empty_collection(strategy):
    async with scratch_database("samp") as database:
        collection = await make_collection(database, f"empty_{strategy}")
        scan, docs = await read_scan(collection, strategy=strategy)
        assert docs == []
        assert scan.stats.sampled == 0
        assert scan.exhausted is True


async def test_missing_collection_reads_as_empty():
    async with scratch_database("samp") as database:
        scan, docs = await read_scan(
            database["does_not_exist"], strategy="full"
        )
        assert docs == []
        assert scan.exhausted is True


async def test_scanning_does_not_change_the_collection():
    async with scratch_database("samp") as database:
        collection = await make_collection(
            database, "readonly", [{"_id": i} for i in range(5)]
        )
        before_indexes = await collection.index_information()
        await read_scan(collection, strategy="full")
        await read_scan(collection, strategy="sample", size=3)
        assert await collection.count_documents({}) == 5
        assert await collection.index_information() == before_indexes


async def test_match_filter_restricts_documents_and_omits_estimate():
    async with scratch_database("samp") as database:
        collection = await make_collection(
            database,
            "filtered",
            [{"_id": i, "active": i % 2 == 0} for i in range(10)],
        )
        scan, docs = await read_scan(
            collection, strategy="full", match={"active": True}
        )
        assert sorted(d["_id"] for d in docs) == [0, 2, 4, 6, 8]
        assert scan.stats.estimated_total is None


# ----------------------------------------- driver commands and server faults


async def test_time_limit_is_passed_to_the_server():
    recorder = CommandRecorder()
    async with scratch_database("samp_cmd", listeners=[recorder]) as database:
        small = await make_collection(
            database, "small", [{"_id": i} for i in range(5)]
        )
        recorder.commands.clear()
        await read_scan(
            small, strategy="full", max_time_ms=1234, batch_size=77
        )
        find_cmds = [cmd for name, cmd in recorder.commands if name == "find"]
        assert len(find_cmds) == 1
        assert find_cmds[0]["maxTimeMS"] == 1234
        assert find_cmds[0]["batchSize"] == 77

        large = await make_collection(
            database, "large", [{"_id": i} for i in range(50)]
        )
        recorder.commands.clear()
        await read_scan(large, strategy="sample", size=5, max_time_ms=1234)
        agg_cmds = [
            cmd for name, cmd in recorder.commands if name == "aggregate"
        ]
        assert len(agg_cmds) == 1
        assert agg_cmds[0]["pipeline"] == [{"$sample": {"size": 5}}]
        assert agg_cmds[0]["maxTimeMS"] == 1234


async def test_no_write_stage_is_ever_used():
    recorder = CommandRecorder()
    async with scratch_database("samp_ro", listeners=[recorder]) as database:
        collection = await make_collection(
            database, "large", [{"_id": i} for i in range(50)]
        )
        recorder.commands.clear()
        await read_scan(collection, strategy="sample", size=5)
        agg_cmds = [
            cmd for name, cmd in recorder.commands if name == "aggregate"
        ]
        assert len(agg_cmds) == 1
        pipeline = agg_cmds[0]["pipeline"]
        assert {stage_name for stage in pipeline for stage_name in stage} == {
            "$sample"
        }
        assert not agg_cmds[0].get("allowDiskUse")


@pytest.mark.parametrize("strategy", ["full", "head", "recent", "sample"])
async def test_timeout_keeps_what_was_read_and_does_not_raise(strategy):
    app_name = unique_app_name()
    db_name = unique_database_name("samp_to")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        database = client[db_name]
        try:
            collection = await make_collection(
                database, "items", [{"_id": i} for i in range(50)]
            )
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["getMore"], "errorCode": 50},
            ):
                scan, docs = await read_scan(
                    collection,
                    strategy=strategy,
                    size=40,
                    batch_size=3,
                )
            assert len(docs) == 3
            assert scan.exhausted is False
            assert scan.stats.sampled == 3
            assert any("timed out" in note for note in scan.notes)
        finally:
            await client.drop_database(db_name)


async def test_unknown_estimate_is_reported_as_none():
    app_name = unique_app_name()
    db_name = unique_database_name("samp_est")
    async with AsyncMongoClient(server_dsn(), appName=app_name) as client:
        database = client[db_name]
        try:
            collection = await make_collection(database, "items", [{"_id": 1}])
            async with failpoint(
                client,
                mode={"times": 1},
                data={"failCommands": ["count"], "errorCode": 166},
            ):
                scan, docs = await read_scan(collection, strategy="full")
            assert len(docs) == 1
            assert scan.stats.estimated_total is None
        finally:
            await client.drop_database(db_name)


class StaleEstimateCursor:
    def __init__(self, docs: list[dict], limit: int | None):
        self._docs = docs[:limit] if limit else list(docs)

    def __aiter__(self):
        return self._each()

    async def _each(self):
        for doc in self._docs:
            yield doc


class StaleEstimateCollection:
    def __init__(self, docs: list[dict], stale_estimate: int):
        self._docs = docs
        self._stale_estimate = stale_estimate
        self.find_kwargs: list[dict] = []

    async def estimated_document_count(self) -> int:
        return self._stale_estimate

    def find(self, _filter, **kwargs):
        self.find_kwargs.append(dict(kwargs))
        return StaleEstimateCursor(self._docs, kwargs.get("limit"))


async def test_sample_with_stale_low_estimate_still_enforces_size_limit():
    collection = StaleEstimateCollection(
        [{"_id": i} for i in range(50)], stale_estimate=3
    )
    scan, docs = await read_scan(collection, strategy="sample", size=10)
    assert len(docs) == 10
    assert scan.stats.sampled == 10
    assert scan.exhausted is False
    assert collection.find_kwargs[0].get("limit") == 11


async def test_sample_with_low_estimate_ignores_max_documents_cap():
    async with scratch_database("samp_cap") as database:
        collection = await make_collection(
            database, "small", [{"_id": i} for i in range(10)]
        )
        scan, docs = await read_scan(
            collection, strategy="sample", size=15, max_documents=4
        )
        assert len(docs) == 10
        assert scan.stats.sampled == 10
        assert scan.exhausted is True


class BuggyEstimateCollection:
    async def estimated_document_count(self) -> int:
        raise RuntimeError("unexpected driver bug")

    async def aggregate(self, *_args, **_kwargs):
        return StaleEstimateCursor([], None)


async def test_estimate_does_not_swallow_programming_bugs():
    with pytest.raises(RuntimeError, match="unexpected driver bug"):
        await read_scan(BuggyEstimateCollection(), strategy="sample", size=5)
