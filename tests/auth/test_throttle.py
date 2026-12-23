"""Parallel valid password logins must not trip the failed-attempt throttle
(even when concurrency exceeds per_user or per_address, or after per_user - 1
prior wrong attempts), while wrong passwords keep full brute-force lockout
protection across MongoThrottle and LoginThrottle. Real database, no mocks.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from beanie.auth import (
    Auth,
    BasicStrategy,
    Credential,
    Identifier,
    Identifiers,
    LoginThrottle,
    MFARealm,
    MongoThrottle,
    PasswordHasher,
    RequestInfo,
    Token,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.exceptions import TooManyAttemptsError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.database import init

pytestmark = pytest.mark.feature

COLLECTION = "auth_test_throttle_parallel"
PASSWORD = "a-long-enough-valid-password"
EMAIL = {"email": "alice@example.com"}


class Member(User):
    class Settings:
        name = "throttle_parallel_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "throttle_parallel_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "throttle_parallel_tokens"
        indexes = Token.Settings.indexes


class StringIdMember(User):
    id: str

    class Settings:
        name = "throttle_string_id_members"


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


def make_auth(throttle: Any) -> Auth[Member]:
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        throttle=throttle,
        mfa=MFARealm.disabled(),
    )


async def test_parallel_valid_password_logins_succeed_with_mongo_throttle() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        throttle = MongoThrottle(
            db,
            collection=COLLECTION,
            per_user=5,
            per_address=3,
            slow_delay=2.0,
        )
        auth = make_auth(throttle)
        alice = await auth.register(identifiers=EMAIL, password=PASSWORD)

        # 8 concurrent valid logins from the same address (exceeds both per_user=5 and per_address=3)
        same_addr = await asyncio.gather(
            *(
                auth.authenticate(
                    "alice@example.com", PASSWORD, address="198.51.100.10"
                )
                for _ in range(8)
            ),
            return_exceptions=True,
        )
        assert all(
            isinstance(r, Member) and r.id == alice.id for r in same_addr
        ), same_addr

        # 8 concurrent valid logins from 8 distinct addresses
        diff_addr = await asyncio.gather(
            *(
                auth.authenticate(
                    "alice@example.com",
                    PASSWORD,
                    address=f"198.51.100.{20 + i}",
                )
                for i in range(8)
            ),
            return_exceptions=True,
        )
        assert all(
            isinstance(r, Member) and r.id == alice.id for r in diff_addr
        ), diff_addr

        # 8 concurrent valid logins with no client address
        no_addr = await asyncio.gather(
            *(
                auth.authenticate("alice@example.com", PASSWORD, address=None)
                for _ in range(8)
            ),
            return_exceptions=True,
        )
        assert all(
            isinstance(r, Member) and r.id == alice.id for r in no_addr
        ), no_addr

        # Distinct users behind one NAT IP exceeding per_address=3
        users = [
            await auth.register(
                identifiers={"email": f"nat{i}@example.com"},
                password=PASSWORD,
            )
            for i in range(6)
        ]
        nat_results = await asyncio.gather(
            *(
                auth.authenticate(
                    f"nat{i}@example.com", PASSWORD, address="198.51.100.99"
                )
                for i in range(6)
            ),
            return_exceptions=True,
        )
        assert all(
            isinstance(res, Member) and res.id == expected.id
            for res, expected in zip(nat_results, users, strict=True)
        ), nat_results


async def test_parallel_valid_password_logins_succeed_with_login_throttle() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken):
        throttle = LoginThrottle(per_user=5, per_address=3, slow_delay=2.0)
        auth = make_auth(throttle)
        alice = await auth.register(identifiers=EMAIL, password=PASSWORD)

        # Exceeds both per_user=5 and per_address=3 from one IP
        results = await asyncio.gather(
            *(
                auth.authenticate(
                    "alice@example.com", PASSWORD, address="198.51.100.40"
                )
                for _ in range(8)
            ),
            return_exceptions=True,
        )
        assert all(
            isinstance(r, Member) and r.id == alice.id for r in results
        ), results

        # Distinct users behind one IP exceeding per_address=3
        users = [
            await auth.register(
                identifiers={"email": f"mem{i}@example.com"},
                password=PASSWORD,
            )
            for i in range(6)
        ]
        nat_results = await asyncio.gather(
            *(
                auth.authenticate(
                    f"mem{i}@example.com", PASSWORD, address="198.51.100.41"
                )
                for i in range(6)
            ),
            return_exceptions=True,
        )
        assert all(
            isinstance(res, Member) and res.id == expected.id
            for res, expected in zip(nat_results, users, strict=True)
        ), nat_results


async def test_parallel_valid_logins_succeed_after_prior_wrong_attempts() -> (
    None
):
    """Even when the account already has per_user - 1 prior failures, concurrent
    valid password logins must succeed and clear the failure counter."""
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        throttle = MongoThrottle(
            db,
            collection=COLLECTION,
            per_user=5,
            per_address=10,
            slow_delay=2.0,
        )
        auth = make_auth(throttle)
        alice = await auth.register(identifiers=EMAIL, password=PASSWORD)

        # 4 prior wrong attempts (per_user - 1)
        for _ in range(4):
            assert (
                await auth.authenticate(
                    "alice@example.com",
                    "wrong-prior-password",
                    address="198.51.100.45",
                )
                is None
            )

        # 6 concurrent valid logins must all succeed without tripping per_user=5
        results = await asyncio.gather(
            *(
                auth.authenticate(
                    "alice@example.com", PASSWORD, address="198.51.100.45"
                )
                for _ in range(6)
            ),
            return_exceptions=True,
        )
        assert all(
            isinstance(r, Member) and r.id == alice.id for r in results
        ), results


async def test_parallel_valid_basic_strategy_requests_are_not_throttled() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        throttle = MongoThrottle(
            db,
            collection=COLLECTION,
            per_user=5,
            per_address=3,
            slow_delay=2.0,
        )
        auth = make_auth(throttle)
        alice = await auth.register(identifiers=EMAIL, password=PASSWORD)
        strategy = BasicStrategy()
        credential = Credential(
            transport="basic", username="alice@example.com", value=PASSWORD
        )
        request = RequestInfo(address="198.51.100.50")

        outcomes = await asyncio.gather(
            *(strategy.identify(auth, credential, request) for _ in range(8))
        )
        assert all(
            o.reason is None
            and o.principal is not None
            and o.principal.user.id == alice.id
            for o in outcomes
        ), outcomes


@pytest.mark.parametrize("backend", ["mongo", "memory"])
async def test_wrong_passwords_still_enforce_lockout_and_parallel_burst_limit(
    backend: str,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        throttle: Any = (
            MongoThrottle(
                env.database,
                collection=COLLECTION,
                per_user=3,
                slow_delay=0,
            )
            if backend == "mongo"
            else LoginThrottle(per_user=3, slow_delay=0)
        )
        auth = make_auth(throttle)
        await auth.register(identifiers=EMAIL, password=PASSWORD)

        results = await asyncio.gather(
            *(
                auth.authenticate(
                    "alice@example.com",
                    "wrong-password-attempt",
                    address="198.51.100.60",
                )
                for _ in range(10)
            ),
            return_exceptions=True,
        )
        assert sum(r is None for r in results) == 3
        throttled = [r for r in results if isinstance(r, TooManyAttemptsError)]
        assert len(throttled) == 7
        for err in throttled:
            assert "too many attempts" in str(err).lower()
            assert "wait " in (err.beanie_hint or "").lower()

        # Once locked by wrong passwords, even a valid password is refused
        with pytest.raises(TooManyAttemptsError) as locked:
            await auth.authenticate(
                "alice@example.com", PASSWORD, address="198.51.100.60"
            )
        assert "too many attempts" in str(locked.value).lower()
        assert "wait " in (locked.value.beanie_hint or "").lower()


async def test_wrong_passwords_across_distinct_addresses_trigger_slow_delay() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken) as env:
        throttle = MongoThrottle(
            env.database,
            collection=COLLECTION,
            per_user=5,
            slow_delay=2.0,
        )
        auth = make_auth(throttle)
        await auth.register(identifiers=EMAIL, password=PASSWORD)

        # 5 wrong attempts from 5 distinct addresses reach slow_after=5
        for i in range(5):
            assert (
                await auth.authenticate(
                    "alice@example.com",
                    "wrong-password-attempt",
                    address=f"198.51.100.{70 + i}",
                )
                is None
            )

        # Next attempt from a fresh 6th address hits slow_delay
        with pytest.raises(TooManyAttemptsError) as slowed:
            await auth.authenticate(
                "alice@example.com",
                "wrong-password-attempt",
                address="198.51.100.80",
            )
        assert "too many attempts" in str(slowed.value).lower()
        assert "wait " in (slowed.value.beanie_hint or "").lower()


@pytest.mark.parametrize("backend", ["mongo", "memory"])
async def test_owner_with_right_password_succeeds_during_distributed_slowdown(
    backend: str,
) -> None:
    """Per-name slow-down from rotating stranger IPs must not lock out the
    real owner supplying the right password, while wrong passwords stay
    throttled and explicit pair/address hard locks still refuse all tries."""
    async with init(Member, MemberIdentifier, MemberToken) as env:
        clock: Clock | Ticks
        throttle: MongoThrottle | LoginThrottle
        if backend == "mongo":
            mongo_clock = Clock()
            clock = mongo_clock
            throttle = MongoThrottle(
                env.database,
                collection=COLLECTION,
                per_user=5,
                per_address=10,
                window=900,
                slow_delay=2.0,
                clock=mongo_clock,
            )
        else:
            mem_clock = Ticks()
            clock = mem_clock
            throttle = LoginThrottle(
                per_user=5,
                per_address=10,
                window=900,
                slow_delay=2.0,
                clock=mem_clock,
            )
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            throttle=throttle,
            mfa=MFARealm.disabled(),
        )
        alice = await auth.register(identifiers=EMAIL, password=PASSWORD)

        # Stranger sends 5 wrong passwords from 5 distinct addresses to trigger
        # the per-name slow-down without locking any single address.
        for i in range(5):
            assert (
                await auth.authenticate(
                    "alice@example.com",
                    "wrong-stranger-password",
                    address=f"198.51.100.{i + 1}",
                )
                is None
            )

        # Immediately inside slow_delay: a wrong password from a fresh address
        # must still be refused with TooManyAttemptsError.
        with pytest.raises(TooManyAttemptsError) as wrong_slowed:
            await auth.authenticate(
                "alice@example.com",
                "wrong-stranger-password",
                address="198.51.100.99",
            )
        assert wrong_slowed.value.wait == pytest.approx(2.0, abs=0.1)
        assert "too many attempts" in str(wrong_slowed.value).lower()
        assert "wait " in (wrong_slowed.value.beanie_hint or "").lower()

        # Right password from the owner's fresh address must succeed even while
        # slow-down is active.
        logged_in = await auth.authenticate(
            "alice@example.com", PASSWORD, address="198.51.100.200"
        )
        assert logged_in is not None
        assert logged_in.id == alice.id

        # Sustained attack: stranger re-triggers slow-down from rotating IPs
        # every cycle; wrong passwords stay refused while the owner gets in.
        for cycle in range(3):
            for j in range(5):
                assert (
                    await auth.authenticate(
                        "alice@example.com",
                        "wrong-stranger-password",
                        address=f"203.0.113.{cycle * 10 + j + 1}",
                    )
                    is None
                )
            clock.advance(0.5)
            with pytest.raises(TooManyAttemptsError) as cycle_wrong:
                await auth.authenticate(
                    "alice@example.com",
                    "wrong-stranger-password",
                    address=f"203.0.113.{200 + cycle}",
                )
            assert cycle_wrong.value.wait == pytest.approx(1.5, abs=0.1)
            assert "too many attempts" in str(cycle_wrong.value).lower()
            assert "wait " in (cycle_wrong.value.beanie_hint or "").lower()

            owner = await auth.authenticate(
                "alice@example.com", PASSWORD, address="198.51.100.201"
            )
            assert owner is not None
            assert owner.id == alice.id

        # Hard-lock control 1: single-IP pair hard lock (per_user=5 from one IP
        # with per_address=10 and slow_delay=2.0) refuses even the right
        # password both initially AND during the final seconds when remaining
        # wait < slow_delay, while a different IP still succeeds.
        for _ in range(5):
            assert (
                await auth.authenticate(
                    "alice@example.com",
                    "wrong-stranger-password",
                    address="198.51.100.210",
                )
                is None
            )
        with pytest.raises(TooManyAttemptsError) as pair_locked:
            await auth.authenticate(
                "alice@example.com", PASSWORD, address="198.51.100.210"
            )
        assert pair_locked.value.wait == pytest.approx(900.0, abs=1.0)
        assert "too many attempts" in str(pair_locked.value).lower()
        assert "wait " in (pair_locked.value.beanie_hint or "").lower()

        clock.advance(898.5)
        with pytest.raises(TooManyAttemptsError) as pair_near_expiry:
            await auth.authenticate(
                "alice@example.com", PASSWORD, address="198.51.100.210"
            )
        assert pair_near_expiry.value.wait == pytest.approx(1.5, abs=0.1)
        assert "too many attempts" in str(pair_near_expiry.value).lower()
        assert "wait " in (pair_near_expiry.value.beanie_hint or "").lower()

        other_ip = await auth.authenticate(
            "alice@example.com", PASSWORD, address="198.51.100.211"
        )
        assert other_ip is not None
        assert other_ip.id == alice.id

        # Hard-lock control 2: address lock (per_address=10) refuses even the
        # right password from that locked address, including when remaining
        # wait < slow_delay.
        for j in range(10):
            assert (
                await auth.authenticate(
                    f"unknown{j}@example.com",
                    "wrong-stranger-password",
                    address="198.51.100.220",
                )
                is None
            )
        with pytest.raises(TooManyAttemptsError) as addr_locked:
            await auth.authenticate(
                "alice@example.com", PASSWORD, address="198.51.100.220"
            )
        assert addr_locked.value.wait == pytest.approx(900.0, abs=1.0)
        assert "too many attempts" in str(addr_locked.value).lower()
        assert "wait " in (addr_locked.value.beanie_hint or "").lower()

        clock.advance(898.5)
        with pytest.raises(TooManyAttemptsError) as addr_near_expiry:
            await auth.authenticate(
                "alice@example.com", PASSWORD, address="198.51.100.220"
            )
        assert addr_near_expiry.value.wait == pytest.approx(1.5, abs=0.1)
        assert "too many attempts" in str(addr_near_expiry.value).lower()
        assert "wait " in (addr_near_expiry.value.beanie_hint or "").lower()

        # Hard-lock control 3: without an address (address=None), per_user
        # failures lock the name itself and refuse even the right password,
        # including when remaining wait < slow_delay.
        for _ in range(5):
            assert (
                await auth.authenticate(
                    "alice@example.com",
                    "wrong-stranger-password",
                    address=None,
                )
                is None
            )
        with pytest.raises(TooManyAttemptsError) as no_addr_locked:
            await auth.authenticate(
                "alice@example.com", PASSWORD, address=None
            )
        assert no_addr_locked.value.wait == pytest.approx(900.0, abs=1.0)
        assert "too many attempts" in str(no_addr_locked.value).lower()
        assert "wait " in (no_addr_locked.value.beanie_hint or "").lower()

        clock.advance(898.5)
        with pytest.raises(TooManyAttemptsError) as no_addr_near_expiry:
            await auth.authenticate(
                "alice@example.com", PASSWORD, address=None
            )
        assert no_addr_near_expiry.value.wait == pytest.approx(1.5, abs=0.1)
        assert "too many attempts" in str(no_addr_near_expiry.value).lower()
        assert "wait " in (no_addr_near_expiry.value.beanie_hint or "").lower()


async def test_owner_succeeds_during_slowdown_with_default_auth_mongo_throttle() -> (
    None
):
    """Default Auth (using its implicit MongoThrottle with Auth's clock)
    allows the real owner in with the right password during rotating-IPv6
    slow-down."""
    async with init(Member, MemberIdentifier, MemberToken):
        clock = Clock()
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            clock=clock,
            mfa=MFARealm.disabled(),
        )
        alice = await auth.register(identifiers=EMAIL, password=PASSWORD)

        for i in range(5):
            assert (
                await auth.authenticate(
                    "alice@example.com",
                    "wrong-password-attempt",
                    address=f"2001:db8:{i + 1}::1",
                )
                is None
            )

        with pytest.raises(TooManyAttemptsError) as slowed:
            await auth.authenticate(
                "alice@example.com",
                "wrong-password-attempt",
                address="2001:db8:50::1",
            )
        assert slowed.value.wait == pytest.approx(2.0, abs=0.1)
        assert "too many attempts" in str(slowed.value).lower()
        assert "wait " in (slowed.value.beanie_hint or "").lower()

        owner = await auth.authenticate(
            "alice@example.com", PASSWORD, address="2001:db8:99::1"
        )
        assert owner is not None
        assert owner.id == alice.id


async def test_parallel_register_route_enforces_exact_attempt_limit() -> None:
    """Concurrent POST /register bursts from one address must reserve attempts
    atomically so at most per_address registrations succeed, 429 responses carry
    the full TooManyAttemptsError payload, and the IP budget is shared with
    login attempts."""
    async with init(Member, MemberIdentifier, MemberToken) as env:
        throttle = MongoThrottle(
            env.database,
            collection=COLLECTION,
            per_user=30,
            per_address=5,
            slow_delay=0.0,
        )
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            throttle=throttle,
            mfa=MFARealm.disabled(),
        )
        app = FastAPI()
        add_beanie_error_handlers(app)
        app.include_router(
            FastAPIAuth(auth).router(register=True), prefix="/auth"
        )

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(
                app=app, client=("198.51.100.77", 12345)
            ),
            base_url="https://test",
        ) as client:
            responses = await asyncio.gather(
                *(
                    client.post(
                        "/auth/register",
                        json={
                            "identifiers": {"email": f"burst{i}@example.com"},
                            "password": PASSWORD,
                        },
                    )
                    for i in range(25)
                )
            )

        accepted = [r for r in responses if r.status_code == 202]
        limited = [r for r in responses if r.status_code == 429]
        assert len(accepted) == 5, [r.status_code for r in responses]
        assert len(limited) == 20, [r.status_code for r in responses]
        for resp in limited:
            assert int(resp.headers["retry-after"]) >= 1
            detail = resp.json()["detail"]
            assert detail["code"] == "too_many_attempts"
            assert "too many attempts" in detail["message"].lower()
            assert "wait " in detail["hint"].lower()
        assert await Member.find_all().count() == 5

        # Registration shares the IP address budget with login attempts.
        with pytest.raises(TooManyAttemptsError) as shared_ip_locked:
            await auth.authenticate(
                "burst0@example.com", PASSWORD, address="198.51.100.77"
            )
        assert "too many attempts" in str(shared_ip_locked.value).lower()
        assert "wait " in (shared_ip_locked.value.beanie_hint or "").lower()


async def test_default_mongo_throttle_uses_auth_clock() -> None:
    """When Auth creates its default MongoThrottle, it must wire Auth's clock
    so time-controlled lock expiry follows the injected clock."""
    async with init(Member, MemberIdentifier, MemberToken):
        clock = Clock()
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            clock=clock,
            mfa=MFARealm.disabled(),
        )
        alice = await auth.register(identifiers=EMAIL, password=PASSWORD)

        for _ in range(5):
            assert (
                await auth.authenticate(
                    "alice@example.com",
                    "wrong-password-attempt",
                    address="198.51.100.88",
                )
                is None
            )

        with pytest.raises(TooManyAttemptsError) as first_lock:
            await auth.authenticate(
                "alice@example.com", PASSWORD, address="198.51.100.88"
            )
        assert first_lock.value.wait == pytest.approx(900.0, abs=1.0)
        assert "too many attempts" in str(first_lock.value).lower()
        assert "wait " in (first_lock.value.beanie_hint or "").lower()

        clock.advance(450)
        with pytest.raises(TooManyAttemptsError) as half_lock:
            await auth.authenticate(
                "alice@example.com", PASSWORD, address="198.51.100.88"
            )
        assert half_lock.value.wait == pytest.approx(450.0, abs=1.0)

        clock.advance(451)
        logged_in = await auth.authenticate(
            "alice@example.com", PASSWORD, address="198.51.100.88"
        )
        assert logged_in is not None
        assert logged_in.id == alice.id


@pytest.mark.parametrize("backend", ["mongo", "memory"])
async def test_overlong_identifiers_do_not_throttle_user_named_too_long(
    backend: str,
) -> None:
    """Over-long login identifiers use an internal throttle scope and must not
    pollute or lock a real user whose username is 'too-long'."""
    async with init(Member, MemberIdentifier, MemberToken) as env:
        throttle: Any = (
            MongoThrottle(
                env.database,
                collection=COLLECTION,
                per_user=3,
                per_address=30,
                slow_delay=2.0,
            )
            if backend == "mongo"
            else LoginThrottle(per_user=3, per_address=30, slow_delay=2.0)
        )
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.username()],
            hasher=PasswordHasher(scrypt_n=2**12),
            throttle=throttle,
            mfa=MFARealm.disabled(),
        )
        real_user = await auth.register(
            identifiers={"username": "too-long"}, password=PASSWORD
        )

        # 3 over-long identifiers saturate the over-long counter for this IP
        for _ in range(3):
            assert (
                await auth.authenticate(
                    "x" * 300, "wrong-password", address="198.51.100.14"
                )
                is None
            )

        # Control: a 4th over-long identifier from the same IP is still limited
        with pytest.raises(TooManyAttemptsError) as overlong_locked:
            await auth.authenticate(
                "y" * 300, "wrong-password", address="198.51.100.14"
            )
        assert "too many attempts" in str(overlong_locked.value).lower()
        assert "wait " in (overlong_locked.value.beanie_hint or "").lower()

        # The real user named 'too-long' from the same IP is not locked
        assert (
            await auth.authenticate(
                "too-long", "wrong-password", address="198.51.100.14"
            )
            is None
        )
        logged_in = await auth.authenticate(
            "too-long", PASSWORD, address="198.51.100.14"
        )
        assert logged_in is not None
        assert logged_in.id == real_user.id

        # Logging in as 'too-long' must NOT clear the internal over-long lock.
        with pytest.raises(TooManyAttemptsError) as still_overlong_locked:
            await auth.authenticate(
                "z" * 300, "wrong-password", address="198.51.100.14"
            )
        assert "too many attempts" in str(still_overlong_locked.value).lower()
        assert (
            "wait " in (still_overlong_locked.value.beanie_hint or "").lower()
        )


@pytest.mark.parametrize("backend", ["mongo", "memory"])
async def test_literal_account_id_text_does_not_collide_with_account_counter(
    backend: str,
) -> None:
    """Typing literal 'account:<id>' as a login identifier must not share the
    internal per-account counter of that user."""
    async with init(Member, MemberIdentifier, MemberToken) as env:
        throttle: Any = (
            MongoThrottle(
                env.database,
                collection=COLLECTION,
                per_user=3,
                per_address=30,
                slow_delay=2.0,
            )
            if backend == "mongo"
            else LoginThrottle(per_user=3, per_address=30, slow_delay=2.0)
        )
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email(), Identifiers.username()],
            hasher=PasswordHasher(scrypt_n=2**12),
            throttle=throttle,
            mfa=MFARealm.disabled(),
        )
        alice = await auth.register(identifiers=EMAIL, password=PASSWORD)

        for _ in range(3):
            assert (
                await auth.authenticate(
                    f"account:{alice.id}",
                    "wrong-password",
                    address="198.51.100.21",
                )
                is None
            )

        # Control: a 4th literal 'account:<id>' attempt is throttled.
        with pytest.raises(TooManyAttemptsError) as literal_locked:
            await auth.authenticate(
                f"account:{alice.id}",
                "wrong-password",
                address="198.51.100.21",
            )
        assert "too many attempts" in str(literal_locked.value).lower()
        assert "wait " in (literal_locked.value.beanie_hint or "").lower()

        # Alice's own account counter must be untouched
        assert (
            await auth.authenticate(
                "alice@example.com", "wrong-password", address="198.51.100.21"
            )
            is None
        )
        logged_in = await auth.authenticate(
            "alice@example.com", PASSWORD, address="198.51.100.21"
        )
        assert logged_in is not None
        assert logged_in.id == alice.id

        # Alice logging in must NOT clear the literal 'account:<id>' lock.
        with pytest.raises(TooManyAttemptsError) as still_literal_locked:
            await auth.authenticate(
                f"account:{alice.id}",
                "wrong-password",
                address="198.51.100.21",
            )
        assert "too many attempts" in str(still_literal_locked.value).lower()
        assert (
            "wait " in (still_literal_locked.value.beanie_hint or "").lower()
        )


@pytest.mark.parametrize("backend", ["mongo", "memory"])
async def test_case_sensitive_string_user_ids_have_separate_account_counters(
    backend: str,
) -> None:
    """Accounts whose string IDs differ only in case ('Ann' vs 'ann') must
    not share throttle counters or clear each other's lockouts."""
    async with init(StringIdMember, MemberIdentifier, MemberToken) as env:
        throttle: Any = (
            MongoThrottle(
                env.database,
                collection=COLLECTION,
                per_user=3,
                per_address=30,
                slow_delay=0.0,
            )
            if backend == "mongo"
            else LoginThrottle(per_user=3, per_address=30, slow_delay=0.0)
        )
        auth = Auth(
            user_model=StringIdMember,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            throttle=throttle,
            mfa=MFARealm.disabled(),
        )
        upper_user = await auth.register(
            id="Ann",
            identifiers={"email": "ann-upper@example.com"},
            password=PASSWORD,
        )
        lower_user = await auth.register(
            id="ann",
            identifiers={"email": "ann-lower@example.com"},
            password=PASSWORD,
        )

        # Lock 'Ann' on this address
        for _ in range(3):
            assert (
                await auth.authenticate(
                    "ann-upper@example.com",
                    "wrong-password",
                    address="198.51.100.31",
                )
                is None
            )
        with pytest.raises(TooManyAttemptsError) as upper_locked:
            await auth.authenticate(
                "ann-upper@example.com", PASSWORD, address="198.51.100.31"
            )
        assert "too many attempts" in str(upper_locked.value).lower()
        assert "wait " in (upper_locked.value.beanie_hint or "").lower()

        # 'ann' must NOT be locked and logging in as 'ann' must NOT clear 'Ann'
        assert (
            await auth.authenticate(
                "ann-lower@example.com",
                "wrong-password",
                address="198.51.100.31",
            )
            is None
        )
        logged_in = await auth.authenticate(
            "ann-lower@example.com", PASSWORD, address="198.51.100.31"
        )
        assert logged_in is not None
        assert logged_in.id == lower_user.id

        with pytest.raises(TooManyAttemptsError) as still_locked:
            await auth.authenticate(
                "ann-upper@example.com", PASSWORD, address="198.51.100.31"
            )
        assert "too many attempts" in str(still_locked.value).lower()
        assert "wait " in (still_locked.value.beanie_hint or "").lower()
        assert upper_user.id != lower_user.id
