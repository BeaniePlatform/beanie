"""Live-MongoDB tests for the generic keyed fixed-window counter primitive."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from beanie.auth import AttemptAllowed, AttemptDeferred, MongoThrottle
from beanie.auth._throttle import (
    SHARED_COLLECTION,
    CounterState,
    MongoKeyedCounter,
)
from beanie.exceptions import IdentifierError, UsageError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

UNSTORABLE = "bad\ud800key"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


async def test_prepare_alone_and_increment_alone_create_ttl_index() -> None:
    async with scratch_database("throttle_counter_ttl_prepare") as db:
        counter = MongoKeyedCounter(db, window=10.0, clock=Clock())
        await counter.prepare()
        await counter.prepare()

        indexes = await (await db[SHARED_COLLECTION].list_indexes()).to_list()
        ttl = [idx for idx in indexes if "expireAfterSeconds" in idx]
        assert [idx["key"] for idx in ttl] == [{"expires_at": 1}]
        assert ttl[0]["expireAfterSeconds"] == 0

    async with scratch_database("throttle_counter_ttl_auto") as db:
        counter = MongoKeyedCounter(db, window=10.0, clock=Clock())
        await counter.increment("probe")

        indexes = await (await db[SHARED_COLLECTION].list_indexes()).to_list()
        ttl = [idx for idx in indexes if "expireAfterSeconds" in idx]
        assert [idx["key"] for idx in ttl] == [{"expires_at": 1}]
        assert ttl[0]["expireAfterSeconds"] == 0


async def test_increment_get_many_wait_and_window_expiry() -> None:
    async with scratch_database("throttle_counter_window") as db:
        clock = Clock()
        counter = MongoKeyedCounter(
            db, collection="counter_window", window=10.0, clock=clock
        )

        # Empty inputs are safe no-ops
        assert await counter.get_many([]) == {}
        assert await counter.wait({}) == 0.0
        await counter.increment_many([])
        await counter.reset()

        start = clock.now
        await counter.increment("alpha")
        assert await counter.get_many(["alpha", "missing"]) == {
            "alpha": CounterState(
                count=1,
                expires_at=start + timedelta(seconds=10),
                last=start,
            )
        }

        # Second increment in same window updates count and last, keeps expires_at
        clock.advance(3)
        second_at = clock.now
        await counter.increment("alpha")
        assert await counter.get_many(["alpha"]) == {
            "alpha": CounterState(
                count=2,
                expires_at=start + timedelta(seconds=10),
                last=second_at,
            )
        }

        # Exact expiry boundary (expires_at == now) omits the key in get_many and wait
        clock.advance(7)
        assert clock.now == start + timedelta(seconds=10)
        assert await counter.get_many(["alpha"]) == {}
        assert await counter.wait({"alpha": 1}) == 0.0

        # Multi-key increment and distinct per-key ceilings
        await counter.increment_many(["start:1:tok", "src:1", "all"])
        assert (
            await counter.wait({"start:1:tok": 2, "src:1": 3, "all": 10})
            == 0.0
        )

        clock.advance(2)
        await counter.increment_many(["start:1:tok", "src:1", "all"])
        # start:1:tok reached ceiling 2 with 8s left in its window
        assert await counter.wait(
            {"start:1:tok": 2, "src:1": 3, "all": 10}
        ) == pytest.approx(8.0)

        # A second key started later has a longer remaining window; wait returns the max
        await counter.increment("later")
        assert await counter.wait(
            {"start:1:tok": 2, "later": 1}
        ) == pytest.approx(10.0)

        # After first window expires, expired keys are ignored and restart at count 1
        clock.advance(8.5)
        assert await counter.get_many(["start:1:tok"]) == {}
        assert (
            await counter.wait({"start:1:tok": 2, "src:1": 2, "all": 2}) == 0.0
        )
        # "later" still has 1.5s left
        assert await counter.wait({"later": 1}) == pytest.approx(1.5)

        restart = clock.now
        await counter.increment("start:1:tok")
        restarted = await counter.get_many(["start:1:tok"])
        assert restarted["start:1:tok"] == CounterState(
            count=1,
            expires_at=restart + timedelta(seconds=10),
            last=restart,
        )


@pytest.mark.parametrize("tz", [UTC, None], ids=["aware-utc", "naive-utc"])
async def test_wait_counts_down_for_aware_and_naive_clocks(tz: Any) -> None:
    async with scratch_database("throttle_counter_tz") as db:
        clock = Clock()
        clock.now = clock.now.replace(tzinfo=tz)
        counter = MongoKeyedCounter(
            db, collection="counter_tz", window=60.0, clock=clock
        )
        await counter.increment("client:1")
        clock.advance(15)
        assert await counter.wait({"client:1": 1}) == pytest.approx(45.0)
        clock.advance(45)
        assert await counter.wait({"client:1": 1}) == 0.0
        assert await counter.get_many(["client:1"]) == {}


async def test_shared_across_instances_and_isolated_from_mongo_throttle() -> (
    None
):
    async with scratch_database("throttle_counter_shared") as db:
        clock = Clock()
        default_counter = MongoKeyedCounter(db, window=10.0, clock=clock)
        pod_a = MongoKeyedCounter(db, window=10.0, prefix="mcp:", clock=clock)
        pod_b = MongoKeyedCounter(db, window=10.0, prefix="mcp:", clock=clock)
        other = MongoKeyedCounter(
            db, window=10.0, prefix="other:", clock=clock
        )
        login_throttle = MongoThrottle(
            db, per_user=2, window=60.0, slow_delay=0, clock=clock
        )

        # Two instances with the same prefix share counts
        await pod_a.increment("src:10.0.0.1")
        await pod_b.increment("src:10.0.0.1")
        assert await pod_a.wait({"src:10.0.0.1": 2}) == pytest.approx(10.0)
        assert await pod_b.wait({"src:10.0.0.1": 2}) == pytest.approx(10.0)

        # Different prefix is completely isolated
        assert await other.wait({"src:10.0.0.1": 1}) == 0.0
        assert await other.get_many(["src:10.0.0.1"]) == {}

        # Default-prefix counter in SHARED_COLLECTION does not collide with MongoThrottle
        await default_counter.increment("user:alice")
        await default_counter.increment("user:alice")
        await default_counter.increment("address:10.0.0.9")
        await default_counter.increment("address:10.0.0.9")
        assert await login_throttle.wait("alice", "10.0.0.9") == 0.0
        await login_throttle.failed("alice", "10.0.0.9")
        await login_throttle.succeeded("alice")
        assert await default_counter.wait({"user:alice": 2}) == pytest.approx(
            10.0
        )

        # Custom-prefix counter in SHARED_COLLECTION also does not collide
        await pod_a.increment("user:alice")
        await pod_a.increment("user:alice")
        assert await login_throttle.wait("alice", None) == 0.0
        await login_throttle.failed("alice", None)
        await login_throttle.succeeded("alice")
        assert await pod_b.wait({"user:alice": 2}) == pytest.approx(10.0)


async def test_reserve_decrement_reset_and_concurrent_exact_limit() -> None:
    async with scratch_database("throttle_counter_reserve") as db:
        clock = Clock()
        first = MongoKeyedCounter(
            db,
            collection="counter_reserve",
            window=30.0,
            prefix="mcp:",
            clock=clock,
        )
        second = MongoKeyedCounter(
            db,
            collection="counter_reserve",
            window=30.0,
            prefix="mcp:",
            clock=clock,
        )
        other = MongoKeyedCounter(
            db,
            collection="counter_reserve",
            window=30.0,
            prefix="other:",
            clock=clock,
        )

        # Sequential reserve up to limit, then deferred with exact remaining time
        for _ in range(3):
            assert await first.reserve("tok", limit=3) == AttemptAllowed()
        clock.advance(10)
        deferred = await second.reserve("tok", limit=3)
        assert isinstance(deferred, AttemptDeferred)
        assert deferred.seconds == pytest.approx(20.0)
        state = (await first.get_many(["tok"]))["tok"]
        assert state.count == 3

        # Decrement gives one slot back and floors at 0
        await first.decrement("tok")
        assert await second.reserve("tok", limit=3) == AttemptAllowed()
        assert isinstance(await first.reserve("tok", limit=3), AttemptDeferred)

        await first.decrement("never-seen")
        assert await first.get_many(["never-seen"]) == {}

        await first.increment("zero-floor")
        await first.decrement("zero-floor")
        await first.decrement("zero-floor")
        assert (await first.get_many(["zero-floor"]))["zero-floor"].count == 0

        # Empty reset() leaves existing keys intact; named reset() is prefix-isolated
        await first.increment_many(["keep", "drop-a", "drop-b"])
        await other.increment("drop-a")
        await first.reset()
        assert set(await first.get_many(["keep", "drop-a", "drop-b"])) == {
            "keep",
            "drop-a",
            "drop-b",
        }
        await first.reset("drop-a", "drop-b")
        assert set(await first.get_many(["keep", "drop-a", "drop-b"])) == {
            "keep"
        }
        assert set(await other.get_many(["drop-a"])) == {"drop-a"}

        # Exact expiry boundary (expires_at == now) re-opens reserve with fresh window
        clock.advance(20)
        reopen_at = clock.now
        assert await first.reserve("tok", limit=3) == AttemptAllowed()
        assert (await first.get_many(["tok"]))["tok"] == CounterState(
            count=1,
            expires_at=reopen_at + timedelta(seconds=30),
            last=reopen_at,
        )

        # Concurrent callers across two instances receive the exact ceiling
        results = await asyncio.gather(
            *(
                (first if i % 2 else second).reserve("burst", limit=5)
                for i in range(30)
            )
        )
        assert results.count(AttemptAllowed()) == 5
        assert sum(isinstance(r, AttemptDeferred) for r in results) == 25

        # Concurrent first creation allows every caller up to the ceiling
        for batch_index in range(15):
            batch = await asyncio.gather(
                *(
                    first.reserve(f"fresh:{batch_index}", limit=6)
                    for _ in range(6)
                )
            )
            assert batch.count(AttemptAllowed()) == 6, batch_index


async def test_validation_errors_have_clear_messages_and_hints() -> None:
    async with scratch_database("throttle_counter_errors") as db:
        for bad_window in (0, -1.5):
            with pytest.raises(UsageError) as caught:
                MongoKeyedCounter(db, window=bad_window)
            assert "window must be positive" in str(caught.value)
            assert caught.value.beanie_hint is not None
            assert "positive" in caught.value.beanie_hint.lower()
            assert "window" in caught.value.beanie_hint.lower()

        with pytest.raises(IdentifierError) as caught_prefix:
            MongoKeyedCounter(db, prefix=UNSTORABLE)
        assert "prefix" in str(caught_prefix.value).lower()
        assert (
            "not text that can be stored" in str(caught_prefix.value).lower()
        )
        assert caught_prefix.value.beanie_hint is not None
        assert "surrogate" in caught_prefix.value.beanie_hint.lower()

        counter = MongoKeyedCounter(db, collection="counter_errors", window=10)

        # Every key-taking method rejects empty keys and unpaired surrogates
        for call in (
            lambda k: counter.increment(k),
            lambda k: counter.increment_many([k]),
            lambda k: counter.get_many([k]),
            lambda k: counter.wait({k: 1}),
            lambda k: counter.reserve(k, limit=1),
            lambda k: counter.decrement(k),
            lambda k: counter.reset(k),
        ):
            with pytest.raises(UsageError) as caught_empty:
                await call("")
            assert "counter key must not be empty" in str(caught_empty.value)
            assert caught_empty.value.beanie_hint is not None
            assert "non-empty" in caught_empty.value.beanie_hint.lower()

            with pytest.raises(IdentifierError) as caught_surrogate:
                await call(UNSTORABLE)
            assert "key" in str(caught_surrogate.value).lower()
            assert (
                "not text that can be stored"
                in str(caught_surrogate.value).lower()
            )
            assert caught_surrogate.value.beanie_hint is not None
            assert "surrogate" in caught_surrogate.value.beanie_hint.lower()

        # Bad key in increment_many must fail before writing any earlier key
        with pytest.raises(IdentifierError):
            await counter.increment_many(["clean-key", UNSTORABLE])
        assert await counter.get_many(["clean-key"]) == {}

        for bad_limit in (0, -3):
            with pytest.raises(UsageError) as caught_wait:
                await counter.wait({"k": bad_limit})
            assert "limit must be at least 1" in str(caught_wait.value)
            assert caught_wait.value.beanie_hint is not None
            assert "limit" in caught_wait.value.beanie_hint.lower()
            assert "1" in caught_wait.value.beanie_hint

            with pytest.raises(UsageError) as caught_reserve:
                await counter.reserve("k", limit=bad_limit)
            assert "limit must be at least 1" in str(caught_reserve.value)
            assert caught_reserve.value.beanie_hint is not None
            assert "limit" in caught_reserve.value.beanie_hint.lower()
            assert "1" in caught_reserve.value.beanie_hint
