"""Atomic attempt reservation on LoginThrottle and MongoThrottle and Auth integration."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from beanie.auth import (
    AttemptAllowed,
    AttemptDeferred,
    Auth,
    Identifier,
    Identifiers,
    LoginThrottle,
    MFARealm,
    MongoThrottle,
    Token,
    User,
)
from beanie.exceptions import AuthSetupError, TooManyAttemptsError
from tests.support.database import init

pytestmark = pytest.mark.feature

COLLECTION = "auth_test_throttle_attempt"
PASSWORD = "a long enough password"
EMAIL = {"email": "alice@example.com"}


class Member(User):
    class Settings:
        name = "throttle_attempt_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "throttle_attempt_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "throttle_attempt_tokens"
        indexes = Token.Settings.indexes


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class Ticks:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def attempt(
    throttle: Any, user: str, address: str | None = None
) -> AttemptAllowed | AttemptDeferred:
    result = throttle.attempt(user, address)
    if asyncio.iscoroutine(result):
        result = await result
    return result


async def settle(result: Any) -> Any:
    return await result if asyncio.iscoroutine(result) else result


def make_auth(throttle: Any) -> Auth[Member]:
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        throttle=throttle,
        mfa=MFARealm.disabled(),
    )


def test_attempt_results_and_custom_throttle_validation() -> None:
    assert AttemptAllowed() == AttemptAllowed()
    assert AttemptDeferred(2.5).seconds == 2.5
    assert AttemptDeferred(2.5) == AttemptDeferred(2.5)
    assert AttemptAllowed() != AttemptDeferred(1)

    class IncompleteThrottle:
        def wait(self, user: str, address: str | None) -> float:
            return 0.0

        def failed(self, user: str, address: str | None) -> None:
            return None

        def succeeded(self, user: str) -> None:
            return None

    with pytest.raises(AuthSetupError) as caught:
        make_auth(IncompleteThrottle())
    assert "attempt" in caught.value.beanie_hint

    class CustomThrottle(LoginThrottle):
        pass

    mine = CustomThrottle()
    assert make_auth(mine).throttle is mine


@pytest.mark.parametrize("backend", ["memory", "mongo"])
async def test_attempt_limits_window_slowdown_and_address_lock(
    backend: str,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        clock: Clock | Ticks = Clock() if backend == "mongo" else Ticks()

        def build(**limits: Any) -> LoginThrottle | MongoThrottle:
            if backend == "mongo":
                return MongoThrottle(
                    db, collection=COLLECTION, clock=clock, **limits
                )
            return LoginThrottle(clock=clock, **limits)

        # allowed until limit then deferred
        throttle = build(per_user=3, slow_delay=0)
        for _ in range(3):
            assert (
                await attempt(throttle, "alice", "10.0.0.1")
                == AttemptAllowed()
            )
        deferred = await attempt(throttle, "alice", "10.0.0.1")
        assert isinstance(deferred, AttemptDeferred)
        assert deferred.seconds == pytest.approx(900)
        assert await attempt(throttle, "bob", "10.0.0.1") == AttemptAllowed()

        # success gives tries back
        await settle(throttle.succeeded("alice"))
        assert await attempt(throttle, "alice", "10.0.0.1") == AttemptAllowed()

        # deferred attempts are not counted and window ends
        await db.drop_collection(COLLECTION)
        windowed = build(per_user=1, slow_delay=0, window=600)
        assert await attempt(windowed, "alice", "a") == AttemptAllowed()
        for _ in range(3):
            assert isinstance(
                await attempt(windowed, "alice", "a"), AttemptDeferred
            )
        clock.advance(100)
        remaining = await attempt(windowed, "alice", "a")
        assert isinstance(remaining, AttemptDeferred)
        assert remaining.seconds == pytest.approx(500)
        clock.advance(501)
        assert await attempt(windowed, "alice", "a") == AttemptAllowed()

        # many addresses slowed not locked
        await db.drop_collection(COLLECTION)
        slow = build(per_user=2, slow_delay=2)
        await attempt(slow, "alice", "a")
        await attempt(slow, "alice", "b")
        slowed = await attempt(slow, "alice", "c")
        assert isinstance(slowed, AttemptDeferred)
        assert slowed.seconds == pytest.approx(2)
        clock.advance(3)
        assert await attempt(slow, "alice", "c") == AttemptAllowed()

        # failed_address locks address only and ignores None
        await db.drop_collection(COLLECTION)
        addr = build(per_user=5, per_address=2, slow_delay=0)
        await settle(addr.failed_address(None))
        assert await attempt(addr, "alice", None) == AttemptAllowed()
        await settle(addr.failed_address("10.0.0.1"))
        await settle(addr.failed_address("10.0.0.1"))
        assert isinstance(
            await attempt(addr, "alice", "10.0.0.1"), AttemptDeferred
        )
        assert await attempt(addr, "alice", "10.0.0.2") == AttemptAllowed()


@pytest.mark.parametrize("backend", ["memory", "mongo"])
async def test_concurrent_callers_receive_exact_limit(backend: str) -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        clock: Clock | Ticks = Clock() if backend == "mongo" else Ticks()
        throttle: LoginThrottle | MongoThrottle = (
            MongoThrottle(
                db,
                collection=COLLECTION,
                clock=clock,
                per_user=5,
                slow_delay=0,
            )
            if backend == "mongo"
            else LoginThrottle(clock=clock, per_user=5, slow_delay=0)
        )
        results = await asyncio.gather(
            *(attempt(throttle, "alice", "a") for _ in range(40))
        )
        assert results.count(AttemptAllowed()) == 5
        assert sum(isinstance(r, AttemptDeferred) for r in results) == 35


async def test_mongo_throttle_shared_limit_rollback_and_concurrent_creation() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        clock = Clock()
        first = MongoThrottle(
            db, collection=COLLECTION, clock=clock, per_user=4, slow_delay=0
        )
        second = MongoThrottle(
            db, collection=COLLECTION, clock=clock, per_user=4, slow_delay=0
        )
        results = await asyncio.gather(
            *(
                attempt(first if i % 2 else second, "alice", "a")
                for i in range(30)
            )
        )
        assert results.count(AttemptAllowed()) == 4

        # refused slowdown rolls back the pair counter (with and without address)
        await db.drop_collection(COLLECTION)
        slow = MongoThrottle(
            db, collection=COLLECTION, clock=clock, per_user=2, slow_delay=60
        )
        await attempt(slow, "alice", "a")
        await attempt(slow, "alice", "b")
        assert isinstance(await attempt(slow, "alice", "c"), AttemptDeferred)
        found = await db[COLLECTION].find_one(
            {"_id": {"$regex": "^pair:.*\x1fc$"}}
        )
        assert found is None or found["failures"] == 0
        assert isinstance(await attempt(slow, "alice", None), AttemptDeferred)
        found_no_addr = await db[COLLECTION].find_one(
            {"_id": {"$regex": "^pair:.*\x1f$"}}
        )
        assert found_no_addr is None or found_no_addr["failures"] == 0

        # concurrent first creation of a counter allows all up to limit
        await db.drop_collection(COLLECTION)
        burst = MongoThrottle(
            db,
            collection=COLLECTION,
            clock=clock,
            per_user=8,
            per_address=500,
            slow_delay=0,
        )
        for round_index in range(25):
            batch = await asyncio.gather(
                *(attempt(burst, f"name{round_index}", "a") for _ in range(8))
            )
            assert batch.count(AttemptAllowed()) == 8, round_index


async def test_auth_reservation_parallel_logins_and_default_throttle() -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        # initialized Auth defaults to MongoThrottle; explicit LoginThrottle kept
        default_auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            mfa=MFARealm.disabled(),
        )
        assert isinstance(default_auth.throttle, MongoThrottle)
        explicit = LoginThrottle()
        assert make_auth(explicit).throttle is explicit

        # parallel wrong logins cannot exceed limit
        auth = make_auth(
            MongoThrottle(db, collection=COLLECTION, per_user=3, slow_delay=0)
        )
        await auth.register(identifiers=EMAIL, password=PASSWORD)
        results = await asyncio.gather(
            *(
                auth.authenticate(
                    "alice@example.com", "wrong password!!", address="10.0.0.1"
                )
                for _ in range(12)
            ),
            return_exceptions=True,
        )
        assert sum(r is None for r in results) == 3
        assert sum(isinstance(r, TooManyAttemptsError) for r in results) == 9

        # good logins do not count against address; wrong passwords do
        await db.drop_collection(COLLECTION)
        addr_auth = make_auth(
            MongoThrottle(
                db,
                collection=COLLECTION,
                per_user=10,
                per_address=2,
                slow_delay=0,
            )
        )
        for _ in range(5):
            assert (
                await addr_auth.authenticate(
                    "alice@example.com", PASSWORD, address="10.0.0.1"
                )
                is not None
            )
        for _ in range(2):
            assert (
                await addr_auth.authenticate(
                    "alice@example.com", "wrong password!!", address="10.0.0.1"
                )
                is None
            )
        with pytest.raises(TooManyAttemptsError):
            await addr_auth.authenticate(
                "alice@example.com", PASSWORD, address="10.0.0.1"
            )


def test_login_throttle_attempt_counts_address_atomically() -> None:
    ticks = Ticks()
    throttle = LoginThrottle(
        per_user=5, per_address=3, window=60, slow_delay=0, clock=ticks
    )
    outcomes = [
        throttle.attempt(f"spray{i}@example.com", "203.0.113.10")
        for i in range(4)
    ]
    assert outcomes[:3] == [
        AttemptAllowed(),
        AttemptAllowed(),
        AttemptAllowed(),
    ]
    assert isinstance(outcomes[3], AttemptDeferred)
    # Releasing an address with no entries is a safe no-op; releasing one with
    # multiple entries pops one and keeps the remaining entries (allowing 1 more).
    throttle._release_address("203.0.113.99")
    throttle._release_address(None)
    throttle._release_address("203.0.113.10")
    assert throttle.attempt("spray4@example.com", "203.0.113.10") == (
        AttemptAllowed()
    )


async def test_mongo_throttle_attempt_counts_address_atomically_under_concurrency() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        clock = Clock()
        throttle = MongoThrottle(
            db,
            collection=COLLECTION,
            per_user=5,
            per_address=3,
            window=60,
            slow_delay=0,
            clock=clock,
        )
        outcomes = await asyncio.gather(
            *(
                throttle.attempt(f"spray{i}@example.com", "203.0.113.20")
                for i in range(10)
            )
        )
        assert outcomes.count(AttemptAllowed()) == 3
        assert sum(isinstance(r, AttemptDeferred) for r in outcomes) == 7


async def test_authenticate_parallel_burst_from_one_address_respects_per_address_limit() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        auth = make_auth(
            MongoThrottle(
                db,
                collection=COLLECTION,
                per_user=5,
                per_address=3,
                slow_delay=0,
            )
        )
        results = await asyncio.gather(
            *(
                auth.authenticate(
                    f"unknown{i}@example.com",
                    "wrong password!!",
                    address="203.0.113.30",
                )
                for i in range(8)
            ),
            return_exceptions=True,
        )
        assert sum(r is None for r in results) == 3
        throttled = [r for r in results if isinstance(r, TooManyAttemptsError)]
        assert len(throttled) == 5
        for err in throttled:
            assert "too many attempts" in str(err).lower()
            assert "wait " in err.beanie_hint.lower()


async def test_custom_throttle_calls_failed_address_and_skips_builtin_release() -> (
    None
):
    class RecordingThrottle:
        def __init__(self) -> None:
            self.attempts: list[tuple[str, str | None]] = []
            self.failed_addresses: list[str | None] = []
            self.succeeded_keys: list[str] = []

        def wait(self, user: str, address: str | None) -> float:
            return 0.0

        def failed(self, user: str, address: str | None) -> None:
            pass

        def failed_address(self, address: str | None) -> None:
            self.failed_addresses.append(address)

        def attempt(
            self, user: str, address: str | None
        ) -> AttemptAllowed | AttemptDeferred:
            self.attempts.append((user, address))
            return AttemptAllowed()

        def succeeded(self, user: str) -> None:
            self.succeeded_keys.append(user)

    recorder = RecordingThrottle()
    async with init(Member, MemberIdentifier, MemberToken):
        auth = make_auth(recorder)
        await auth.register(identifiers=EMAIL, password=PASSWORD)

        assert (
            await auth.authenticate(
                "alice@example.com", "wrong password!!", address="198.51.100.7"
            )
            is None
        )
        assert recorder.failed_addresses == ["198.51.100.7"]

        found = await auth.authenticate(
            "alice@example.com", PASSWORD, address="198.51.100.7"
        )
        assert found is not None
        assert len(recorder.failed_addresses) == 1
        assert len(recorder.succeeded_keys) == 2
