"""MongoDB-backed login throttle, Unicode spelling sharing, unstorable text, and input limits."""

import inspect
import itertools
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import (
    Auth,
    Identifier,
    Identifiers,
    LoginThrottle,
    MFARealm,
    MongoThrottle,
    Token,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.exceptions import IdentifierError, TooManyAttemptsError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.database import init

pytestmark = pytest.mark.feature

COLLECTION = "auth_test_throttle"
PASSWORD = "a long enough password"
EMAIL = {"email": "alice@example.com"}
UNSTORABLE = "a\ud800@example.com"
FDFA = chr(0xFDFA)
LONG_S = chr(0x17F)
SHARP_S = chr(0xDF)
ADDRESS = "203.0.113.7"


class Member(User):
    class Settings:
        name = "mongo_throttle_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "mongo_throttle_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "mongo_throttle_tokens"
        indexes = Token.Settings.indexes


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def make_throttle(
    db: AsyncDatabase[dict[str, Any]], clock: Clock, **limits: Any
) -> MongoThrottle:
    return MongoThrottle(db, collection=COLLECTION, clock=clock, **limits)


def make_auth(
    throttle: LoginThrottle | MongoThrottle,
    *,
    identifiers: list[Any] | None = None,
) -> Auth[Member]:
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=identifiers or [Identifiers.email()],
        throttle=throttle,
        mfa=MFARealm.disabled(),
    )


def throttle_for(
    backend: str, db: AsyncDatabase[dict[str, Any]]
) -> LoginThrottle | MongoThrottle:
    if backend == "memory":
        return LoginThrottle(per_user=2, per_address=2, window=3600)
    return MongoThrottle(
        db, collection=COLLECTION, per_user=2, per_address=2, window=3600
    )


async def called(method: Any, *arguments: Any) -> Any:
    result = method(*arguments)
    if inspect.isawaitable(result):
        result = await result
    return result


# -- MongoThrottle core behavior ---------------------------------------------


async def test_mongo_throttle_limits_countdown_window_and_ttl_index() -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        clock = Clock()
        throttle = make_throttle(db, clock, per_user=3)
        for _ in range(2):
            await throttle.failed("alice", None)
        assert await throttle.wait("alice", None) == 0
        await throttle.failed("alice", None)
        assert await throttle.wait("alice", None) == 900
        assert await throttle.wait("Alice", None) > 0
        assert await throttle.wait("bob", None) == 0

        indexes = await (await db[COLLECTION].list_indexes()).to_list()
        ttl = [i for i in indexes if "expireAfterSeconds" in i]
        assert [i["key"] for i in ttl] == [{"expires_at": 1}]
        assert ttl[0]["expireAfterSeconds"] == 0

        clock.advance(901)
        assert await throttle.wait("alice", None) == 0
        await throttle.failed("alice", None)
        assert await throttle.wait("alice", None) == 0


@pytest.mark.parametrize("tz", [UTC, None], ids=["aware-utc", "naive-utc"])
async def test_wait_counts_down_for_aware_and_naive_clocks(
    tz: Any,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        clock = Clock()
        clock.now = clock.now.replace(tzinfo=tz)
        throttle = make_throttle(db, clock, per_user=1, window=600)
        await throttle.failed("alice", None)
        clock.advance(100)
        assert await throttle.wait("alice", None) == 500
        clock.advance(501)
        assert await throttle.wait("alice", None) == 0


async def test_mongo_throttle_pair_lock_slowdown_address_limit_and_regex_escape() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        clock = Clock()
        throttle = make_throttle(db, clock, per_user=3, slow_delay=2)
        for _ in range(3):
            await throttle.failed("admin", "10.0.0.1")
        assert await throttle.wait("admin", "10.0.0.1") == 900
        clock.advance(2)
        assert await throttle.wait("admin", "10.0.0.2") == 0

        # distributed slowdown across addresses
        for index in range(3):
            await throttle.failed("target", f"10.1.0.{index}")
        assert await throttle.wait("target", "10.9.9.9") == 2
        clock.advance(1)
        assert await throttle.wait("target", "10.9.9.9") == 1
        clock.advance(1)
        assert await throttle.wait("target", "10.9.9.9") == 0

        # succeeded clears all pairs for that name and escapes regex metachars
        await throttle.succeeded("admin")
        clock.advance(2)
        assert await throttle.wait("admin", "10.0.0.1") == 0

        exact = make_throttle(db, clock, per_user=1, slow_delay=0)
        await exact.failed("a.b", "x")
        await exact.failed("axb", "x")
        await exact.succeeded("a.b")
        assert await exact.wait("a.b", "x") == 0
        assert await exact.wait("axb", "x") > 0

        # address limit covers other names and persists after one user succeeds
        addr = make_throttle(db, clock, per_user=2, per_address=2)
        await addr.failed("alice", "10.0.0.7")
        await addr.failed("alice", "10.0.0.7")
        await addr.succeeded("alice")
        assert await addr.wait("alice", None) == 0
        assert await addr.wait("bob", "10.0.0.7") > 0
        assert await addr.wait("bob", "10.0.0.8") == 0


async def test_two_instances_share_counts_and_warn_once_on_address_lock(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        clock = Clock()
        first = make_auth(make_throttle(db, clock, per_user=3, window=600))
        second = make_auth(make_throttle(db, clock, per_user=3, window=600))
        await first.register(identifiers=EMAIL, password=PASSWORD)

        assert await first.authenticate("alice@example.com", "wrong") is None
        assert await second.authenticate("alice@example.com", "wrong") is None
        assert (
            await second.authenticate("alice@example.com", PASSWORD)
            is not None
        )

        for _ in range(3):
            assert (
                await first.authenticate("alice@example.com", "wrong") is None
            )
        with pytest.raises(TooManyAttemptsError) as caught:
            await second.authenticate("alice@example.com", PASSWORD)
        assert caught.value.wait == 600

        clock.advance(601)
        assert (
            await second.authenticate("alice@example.com", PASSWORD)
            is not None
        )

        warn_throttle = make_throttle(db, clock, per_user=1000, per_address=2)
        for name in ("ann", "bob"):
            await warn_throttle.failed(name, "10.0.0.2")
        with caplog.at_level(logging.WARNING, logger="beanie.auth"):
            assert await warn_throttle.wait("cy", "10.0.0.2") > 0
            assert await warn_throttle.wait("di", "10.0.0.2") > 0
        messages = [r.getMessage() for r in caplog.records]
        assert len(messages) == 1
        assert "10.0.0.2" in messages[0]
        assert "--forwarded-allow-ips" in messages[0]


# -- email pre-lookup, registration clearing, and shared address preservation -


@pytest.mark.parametrize("backend", ["memory", "mongo"])
async def test_prelookup_email_counters_and_registration_clearing(
    backend: str,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database

        class RecordingThrottle(LoginThrottle):
            def __init__(self) -> None:
                super().__init__()
                self.keys: list[str] = []

            def wait(self, user: str, address: str | None) -> float:
                self.keys.append(user)
                return 1.0

        recorder = RecordingThrottle()
        probe = make_auth(recorder)
        for email in ("ann@example.test", "\uff41nn@example.test"):
            with pytest.raises(TooManyAttemptsError):
                await probe.authenticate(email, PASSWORD)

        first, second = recorder.keys
        throttle = (
            LoginThrottle(per_user=1, window=3600)
            if backend == "memory"
            else MongoThrottle(
                db, collection=COLLECTION, per_user=1, window=3600
            )
        )
        auth = make_auth(throttle)
        await auth.attempts_failed(first, None)
        assert await auth.attempts_wait(first, None) > 0
        assert await auth.attempts_wait(second, None) == 0

        await auth.attempts_failed(second, None)
        cleared = throttle.succeeded(first)
        if cleared is not None:
            await cleared
        assert await auth.attempts_wait(first, None) == 0
        assert await auth.attempts_wait(second, None) > 0


@pytest.mark.parametrize("backend", ["memory", "mongo"])
async def test_sign_in_clears_pre_registration_attempts_but_keeps_address_attempts(
    backend: str,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        email_login = make_auth(throttle_for(backend, db))
        email = EMAIL["email"]
        assert await email_login.authenticate(email, PASSWORD) is None
        account = await email_login.register(
            identifiers=EMAIL, password=PASSWORD
        )

        signed_in = await email_login.authenticate(
            f" {email.upper()} ", PASSWORD
        )
        assert signed_in is not None
        assert signed_in.id == account.id

        id_row = await MemberIdentifier.find_one(
            MemberIdentifier.user_id == account.id
        )
        assert id_row is not None
        await id_row.delete()
        for _ in range(2):
            assert await email_login.authenticate(email, PASSWORD) is None
        with pytest.raises(TooManyAttemptsError):
            await email_login.authenticate(email, PASSWORD)

    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        email_login = make_auth(throttle_for(backend, db))
        address = "192.0.2.10"
        alice = await email_login.register(
            identifiers=EMAIL, password=PASSWORD
        )
        bob = await email_login.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )

        assert (
            await email_login.authenticate(
                EMAIL["email"], "mistyped test password", address=address
            )
            is None
        )
        assert (
            await email_login.authenticate(
                EMAIL["email"], PASSWORD, address=address
            )
            is not None
        )
        assert (
            await email_login.authenticate(
                "bob@example.com", "mistyped test password", address=address
            )
            is None
        )
        with pytest.raises(TooManyAttemptsError):
            await email_login.authenticate(
                "bob@example.com", PASSWORD, address=address
            )
        signed_in = await email_login.authenticate(
            "bob@example.com", PASSWORD, address="192.0.2.11"
        )
        assert signed_in is not None
        assert signed_in.id == bob.id
        assert alice.id != bob.id


# -- unstorable surrogate text -----------------------------------------------


@pytest.mark.parametrize("backend", ["memory", "mongo"])
@pytest.mark.parametrize("call", ["wait", "failed", "succeeded"])
async def test_direct_throttle_call_with_unstorable_text_raises_identifier_error(
    backend: str, call: str
) -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        throttle = throttle_for(backend, db)
        args = (UNSTORABLE,) if call == "succeeded" else (UNSTORABLE, None)
        with pytest.raises(
            IdentifierError, match="not text that can be stored"
        ) as caught:
            await called(getattr(throttle, call), *args)
        assert "surrogate" in (caught.value.beanie_hint or "").lower()


@pytest.mark.parametrize("backend", ["memory", "mongo"])
async def test_unstorable_login_name_touches_no_identifier_counter(
    backend: str,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken) as env:
        db = env.database
        auth = make_auth(throttle_for(backend, db))
        await auth.register(identifiers=EMAIL, password=PASSWORD)
        for number in range(3):
            assert (
                await auth.authenticate(
                    UNSTORABLE, PASSWORD, address=f"203.0.113.{number + 20}"
                )
                is None
            )
            assert await auth.authenticate(UNSTORABLE, PASSWORD) is None
        assert (
            await auth.authenticate(
                "alice@example.com", PASSWORD, address="203.0.113.99"
            )
            is not None
        )


# -- Unicode spellings and input limits --------------------------------------


def long_s_spellings(word: str) -> list[str]:
    places = [i for i, char in enumerate(word) if char == "s"]
    out: list[str] = []
    for choice in itertools.product("s" + LONG_S, repeat=len(places)):
        chars = list(word)
        for place, char in zip(places, choice, strict=True):
            chars[place] = char
        out.append("".join(chars))
    return out


def sharp_s_spellings() -> list[str]:
    return [
        "strasse",
        f"stra{SHARP_S}e",
        f"Stra{SHARP_S}e",
        "STRASSE",
        f"STRA{SHARP_S}E",
        f"stra{LONG_S}{LONG_S}e",
        f"stra{LONG_S}se",
        "Strasse",
    ]


@pytest.mark.parametrize("kind", ["long_s", "sharp_s"])
async def test_unicode_spellings_of_a_name_share_one_count(kind: str) -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        auth = make_auth(
            LoginThrottle(per_user=5, per_address=10_000, slow_delay=0),
            identifiers=[Identifiers.username()],
        )
        word = "mississippi" if kind == "long_s" else "strasse"
        await auth.register(identifiers={"username": word}, password=PASSWORD)
        spellings = (
            long_s_spellings(word) if kind == "long_s" else sharp_s_spellings()
        )
        assert len(spellings) >= 8
        allowed = 0
        for typed in spellings:
            try:
                result = await auth.authenticate(
                    typed, "wrong", address=ADDRESS
                )
            except TooManyAttemptsError:
                break
            assert result is None
            allowed += 1
        assert allowed == 5


async def test_huge_login_name_counts_against_address_and_fastapi_answers_422() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken):
        auth = make_auth(
            LoginThrottle(per_address=3),
            identifiers=[Identifiers.email(), Identifiers.username()],
        )
        for _ in range(3):
            assert (
                await auth.authenticate(FDFA * 300, "x", address=ADDRESS)
                is None
            )
        with pytest.raises(TooManyAttemptsError):
            await auth.authenticate("ann", "x", address=ADDRESS)

        app = FastAPI()
        add_beanie_error_handlers(app)
        app.include_router(FastAPIAuth(auth).router(), prefix="/auth")
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="https://test"
        ) as client:
            too_long = await client.post(
                "/auth/login", json={"identifier": "a" * 300, "password": "x"}
            )
            at_limit = await client.post(
                "/auth/login", json={"identifier": "a" * 254, "password": "x"}
            )
        assert too_long.status_code == 422
        assert at_limit.status_code == 401


async def test_many_logins_from_one_address_warn_about_proxy_headers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.username()],
            mfa=MFARealm.disabled(),
        )
        for number in range(5):
            await auth.register(
                identifiers={"username": f"user{number}"}, password=PASSWORD
            )
        with caplog.at_level(logging.WARNING, logger="beanie.auth"):
            for number in range(5):
                user = await auth.authenticate(
                    f"user{number}", PASSWORD, address="10.0.0.2"
                )
                assert user is not None
        messages = [r.getMessage() for r in caplog.records]
        assert len(messages) == 1
        assert "--proxy-headers" in messages[0]
        assert "10.0.0.2" in messages[0]

        caplog.clear()
        other_auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.username()],
            mfa=MFARealm.disabled(),
        )
        with caplog.at_level(logging.WARNING, logger="beanie.auth"):
            for number in range(5):
                await other_auth.authenticate(
                    f"user{number}", PASSWORD, address=f"10.0.0.{number + 10}"
                )
        assert caplog.records == []
