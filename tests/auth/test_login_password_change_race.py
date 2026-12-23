"""Password login and opportunistic rehash must not survive a concurrent password change."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest

from beanie.actions import Insert, before_event
from beanie.auth import (
    AccessRefresh,
    Auth,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    LoginRefused,
    LoginThrottle,
    MFARealm,
    PasswordHasher,
    Session,
    Token,
    TokenSettings,
    User,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

OLD_PASSWORD = "original long password"
NEW_PASSWORD = "updated long password"

BEFORE_TOKEN_INSERT: list[Callable[[], Awaitable[None]]] = []


class LoginRaceUser(User):
    pass


class LoginRaceIdentifier(Identifier):
    pass


class LoginRaceToken(Token):
    @before_event(Insert)
    async def wait_before_insert(self) -> None:
        if BEFORE_TOKEN_INSERT:
            hook = BEFORE_TOKEN_INSERT.pop(0)
            await hook()


@pytest.fixture(autouse=True)
def clear_hooks():
    BEFORE_TOKEN_INSERT.clear()
    yield
    BEFORE_TOKEN_INSERT.clear()


def _make_auth(*, hasher: PasswordHasher | None = None) -> Auth[LoginRaceUser]:
    return Auth(
        user_model=LoginRaceUser,
        identifier_model=LoginRaceIdentifier,
        token_model=LoginRaceToken,
        hasher=hasher or PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=lambda: datetime(2090, 1, 1, 12, tzinfo=UTC),
        tokens=TokenSettings(
            policies={
                "web": Session(),
                "mobile": AccessRefresh(
                    access_format="jwt",
                    access_ttl=timedelta(minutes=15),
                    refresh_ttl=timedelta(days=1),
                ),
            },
            jwt=JWTConfig(
                secret=b"l" * 32,
                issuer="https://local.example.test",
                audience="api",
            ),
        ),
        mfa=MFARealm.disabled(),
    )


async def test_login_with_stale_user_after_password_change_is_refused() -> (
    None
):
    auth = _make_auth()
    async with init(*auth.models):
        await auth.register(
            identifiers={"email": "alice@example.com"},
            password=OLD_PASSWORD,
        )
        stale_user = await auth.authenticate("alice@example.com", OLD_PASSWORD)
        assert stale_user is not None
        assert stale_user.id is not None

        other_request_user = await auth.find_user_by_id(stale_user.id)
        assert other_request_user is not None
        await auth.set_password(other_request_user, NEW_PASSWORD)

        result = await auth.login(stale_user, policy="web")
        assert isinstance(result, LoginRefused)
        assert await auth.tokens(stale_user) == []


async def test_login_in_flight_during_concurrent_set_password_is_refused() -> (
    None
):
    auth = _make_auth()
    async with init(*auth.models):
        await auth.register(
            identifiers={"email": "bob@example.com"},
            password=OLD_PASSWORD,
        )
        user = await auth.authenticate("bob@example.com", OLD_PASSWORD)
        assert user is not None

        in_window = asyncio.Event()
        changed = asyncio.Event()

        async def pause_login_insert() -> None:
            in_window.set()
            await changed.wait()

        BEFORE_TOKEN_INSERT.append(pause_login_insert)

        async def change_password() -> None:
            await in_window.wait()
            await auth.set_password(user, NEW_PASSWORD)
            changed.set()

        result, _ = await asyncio.gather(
            auth.login(user, policy="web"),
            change_password(),
        )
        assert isinstance(result, LoginRefused)
        assert await auth.tokens(user) == []


async def test_jwt_login_in_flight_during_concurrent_set_password_is_refused() -> (
    None
):
    auth = _make_auth()
    async with init(*auth.models):
        await auth.register(
            identifiers={"email": "carol@example.com"},
            password=OLD_PASSWORD,
        )
        user = await auth.authenticate("carol@example.com", OLD_PASSWORD)
        assert user is not None

        in_window = asyncio.Event()
        changed = asyncio.Event()

        async def pause_login_insert() -> None:
            in_window.set()
            await changed.wait()

        BEFORE_TOKEN_INSERT.append(pause_login_insert)

        async def change_password() -> None:
            await in_window.wait()
            await auth.set_password(user, NEW_PASSWORD)
            changed.set()

        result, _ = await asyncio.gather(
            auth.login(user, policy="mobile"),
            change_password(),
        )
        assert isinstance(result, LoginRefused)
        assert await auth.tokens(user) == []


async def test_login_in_flight_during_concurrent_revoke_all_is_refused() -> (
    None
):
    auth = _make_auth()
    async with init(*auth.models):
        await auth.register(
            identifiers={"email": "erin@example.com"},
            password=OLD_PASSWORD,
        )
        user = await auth.authenticate("erin@example.com", OLD_PASSWORD)
        assert user is not None

        in_window = asyncio.Event()
        revoked = asyncio.Event()

        async def pause_login_insert() -> None:
            in_window.set()
            await revoked.wait()

        BEFORE_TOKEN_INSERT.append(pause_login_insert)

        async def revoke_user_sessions() -> None:
            await in_window.wait()
            await auth.revoke_all(user)
            revoked.set()

        result, _ = await asyncio.gather(
            auth.login(user, policy="web"),
            revoke_user_sessions(),
        )
        assert isinstance(result, LoginRefused)
        assert await auth.tokens(user) == []


async def test_opportunistic_rehash_does_not_overwrite_concurrent_password_change() -> (
    None
):
    weak_auth = _make_auth(hasher=PasswordHasher(scrypt_n=2**12))

    rehash_started = threading.Event()
    password_changed = threading.Event()

    class CoordinatedHasher(PasswordHasher):
        def hash(self, password: str) -> str:
            digest = super().hash(password)
            if password == OLD_PASSWORD:
                rehash_started.set()
                password_changed.wait(timeout=5.0)
            return digest

    strong_auth = _make_auth(hasher=CoordinatedHasher(scrypt_n=2**13))
    async with init(*strong_auth.models):
        user = await weak_auth.register(
            identifiers={"email": "dave@example.com"},
            password=OLD_PASSWORD,
        )

        async def change_password_while_rehashing() -> None:
            await asyncio.to_thread(rehash_started.wait, 5.0)
            assert rehash_started.is_set()
            await strong_auth.set_password(user, NEW_PASSWORD)
            password_changed.set()

        await asyncio.gather(
            strong_auth.authenticate("dave@example.com", OLD_PASSWORD),
            change_password_while_rehashing(),
        )

        assert (
            await strong_auth.authenticate("dave@example.com", NEW_PASSWORD)
            is not None
        )
        assert (
            await strong_auth.authenticate("dave@example.com", OLD_PASSWORD)
            is None
        )


async def test_rehash_login_clears_prelookup_throttle_key_and_updates_user_hash() -> (
    None
):
    weak_auth = _make_auth(hasher=PasswordHasher(scrypt_n=2**12))
    throttle = LoginThrottle(per_user=2, per_address=10, slow_delay=0)
    strong_auth = Auth(
        user_model=LoginRaceUser,
        identifier_model=LoginRaceIdentifier,
        token_model=LoginRaceToken,
        hasher=PasswordHasher(scrypt_n=2**13),
        identifiers=[Identifiers.email()],
        throttle=throttle,
        clock=lambda: datetime(2090, 1, 1, 12, tzinfo=UTC),
        tokens=TokenSettings(policies={"web": Session()}),
        mfa=MFARealm.disabled(),
    )
    async with init(*strong_auth.models):
        registered = await weak_auth.register(
            identifiers={"email": "frank@example.com"},
            password=OLD_PASSWORD,
        )
        old_hash = registered.password_hash
        assert old_hash is not None

        # Seed a failure on the pre-lookup identifier key (simulating a
        # failed attempt recorded before or alongside account lookup).
        prelookup_key = strong_auth._prelookup_key("frank@example.com")
        throttle.failed(prelookup_key, "198.51.100.5")
        throttle.failed(prelookup_key, "198.51.100.5")
        assert throttle.wait(prelookup_key, "198.51.100.5") > 0

        # Clear only the address block for a different IP so login runs and
        # triggers needs_rehash, then verify pre-lookup key is cleared.
        found = await strong_auth.authenticate(
            "frank@example.com", OLD_PASSWORD, address="198.51.100.6"
        )
        assert found is not None
        assert found.password_hash != old_hash
        assert throttle.wait(prelookup_key, "198.51.100.5") == 0.0
        issued = await strong_auth.login(found, policy="web")
        assert isinstance(issued, Issued)
