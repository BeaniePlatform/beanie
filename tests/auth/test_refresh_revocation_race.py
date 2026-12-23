"""Refresh rotation in flight must not survive a concurrent revocation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest

from beanie.actions import Insert, before_event
from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    BearerTransport,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    RevokedJWT,
    Token,
    TokenSettings,
    User,
)
from beanie.auth._core._sessions import family_key
from beanie.exceptions import TokenReusedError
from tests.support.database import init, init_with_client_options
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

OLD_PASSWORD = "original long password"
NEW_PASSWORD = "rotated long password"

BEFORE_REFRESH_INSERT: list[Callable[[], Awaitable[None]]] = []


class RefreshRaceUser(User):
    pass


class RefreshRaceIdentifier(Identifier):
    pass


class RefreshRaceToken(Token):
    @before_event(Insert)
    async def wait_before_refresh_insert(self) -> None:
        if self.kind == "refresh" and BEFORE_REFRESH_INSERT:
            hook = BEFORE_REFRESH_INSERT.pop(0)
            await hook()


class RefreshRaceRevokedJWT(RevokedJWT):
    pass


@pytest.fixture(autouse=True)
def clear_hooks():
    BEFORE_REFRESH_INSERT.clear()
    yield
    BEFORE_REFRESH_INSERT.clear()


def _make_opaque_auth() -> Auth[RefreshRaceUser]:
    return Auth(
        user_model=RefreshRaceUser,
        identifier_model=RefreshRaceIdentifier,
        token_model=RefreshRaceToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        tokens=TokenSettings(
            policies={
                "mobile": AccessRefresh(
                    access_format="opaque",
                    access_ttl=timedelta(minutes=15),
                    refresh_ttl=timedelta(days=1),
                )
            }
        ),
        mfa=MFARealm.disabled(),
    )


def _make_jwt_auth() -> Auth[RefreshRaceUser]:
    return Auth(
        user_model=RefreshRaceUser,
        identifier_model=RefreshRaceIdentifier,
        token_model=RefreshRaceToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=lambda: datetime(2090, 1, 1, 12, tzinfo=UTC),
        tokens=TokenSettings(
            policies={
                "mobile": AccessRefresh(
                    access_format="jwt",
                    access_ttl=timedelta(minutes=15),
                    refresh_ttl=timedelta(days=1),
                )
            },
            jwt=JWTConfig(
                secret=b"r" * 32,
                issuer="https://local.example.test",
                audience="api",
            ),
            jwt_revoked_model=RefreshRaceRevokedJWT,
            backends=[Backend(BearerTransport(), JWTStrategy())],
        ),
        mfa=MFARealm.disabled(),
    )


async def test_refresh_in_flight_does_not_survive_concurrent_set_password() -> (
    None
):
    auth = _make_opaque_auth()
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "alice@example.com"},
            password=OLD_PASSWORD,
        )
        first = await auth.login(user, policy="mobile")
        assert isinstance(first, Issued)
        assert first.refresh_token is not None

        in_window = asyncio.Event()
        revoked = asyncio.Event()

        async def pause_rotation() -> None:
            in_window.set()
            await revoked.wait()

        BEFORE_REFRESH_INSERT.append(pause_rotation)

        async def change_password() -> None:
            await in_window.wait()
            await auth.set_password(user, NEW_PASSWORD)
            revoked.set()

        refreshed, _ = await asyncio.gather(
            auth.refresh(first.refresh_token),
            change_password(),
        )
        assert refreshed is None
        assert await auth.tokens(user) == []


async def test_refresh_in_flight_does_not_survive_concurrent_revoke_all_with_jwt_deny_list() -> (
    None
):
    auth = _make_jwt_auth()
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "bob@example.com"},
            password=OLD_PASSWORD,
        )
        first = await auth.login(user, policy="mobile")
        assert isinstance(first, Issued)
        assert first.refresh_token is not None
        row = await auth.lookup(first.refresh_token)
        assert row is not None
        assert row.family is not None
        family = row.family

        in_window = asyncio.Event()
        revoked = asyncio.Event()

        async def pause_rotation() -> None:
            in_window.set()
            await revoked.wait()

        BEFORE_REFRESH_INSERT.append(pause_rotation)

        async def revoke_user() -> None:
            await in_window.wait()
            await auth.revoke_all(user)
            revoked.set()

        refreshed, _ = await asyncio.gather(
            auth.refresh(first.refresh_token),
            revoke_user(),
        )
        assert refreshed is None
        assert await auth.tokens(user) == []
        deny_row = await RefreshRaceRevokedJWT.find_one(
            {"jti": family_key(family)}
        )
        assert deny_row is not None
        identified = await auth.identify(
            RequestInfo(headers={"authorization": f"Bearer {first.token}"})
        )
        assert identified.principal is None


async def test_refresh_in_flight_does_not_survive_concurrent_reuse_detection() -> (
    None
):
    auth = _make_opaque_auth()
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "carol@example.com"},
            password=OLD_PASSWORD,
        )
        first = await auth.login(user, policy="mobile")
        assert isinstance(first, Issued)
        assert first.refresh_token is not None

        second = await auth.refresh(first.refresh_token)
        assert isinstance(second, Issued)
        assert second.refresh_token is not None

        in_window = asyncio.Event()
        reuse_done = asyncio.Event()

        async def pause_rotation() -> None:
            in_window.set()
            await reuse_done.wait()

        BEFORE_REFRESH_INSERT.append(pause_rotation)

        async def replay_old_token() -> None:
            await in_window.wait()
            with pytest.raises(TokenReusedError):
                await auth.refresh(first.refresh_token)
            reuse_done.set()

        refreshed, _ = await asyncio.gather(
            auth.refresh(second.refresh_token),
            replay_old_token(),
        )
        assert refreshed is None
        assert await auth.tokens(user) == []


async def test_refresh_concurrent_reuse_race_denies_family_jwts() -> None:
    auth = _make_jwt_auth()
    async with init_with_client_options(
        *auth.models, client_options={"appName": unique_app_name()}
    ) as database:
        user = await auth.register(
            identifiers={"email": "dave@example.com"},
            password=OLD_PASSWORD,
        )
        first = await auth.login(user, policy="mobile")
        assert isinstance(first, Issued)
        assert first.refresh_token is not None
        row = await auth.lookup(first.refresh_token)
        assert row is not None
        assert row.family is not None
        family = row.family

        token_collection = RefreshRaceToken.get_pymongo_collection().name
        async with failpoint(
            database.client,
            mode={"times": 1},
            data={
                "failCommands": ["update"],
                "namespace": f"{database.name}.{token_collection}",
                "blockConnection": True,
                "blockTimeMS": 500,
            },
        ):
            outcomes = await asyncio.gather(
                auth.refresh(first.refresh_token),
                auth.refresh(first.refresh_token),
                return_exceptions=True,
            )

        winners = [o for o in outcomes if isinstance(o, Issued)]
        reused = [o for o in outcomes if isinstance(o, TokenReusedError)]
        assert len(winners) == 1
        assert len(reused) == 1
        assert await auth.tokens(user) == []
        deny_row = await RefreshRaceRevokedJWT.find_one(
            {"jti": family_key(family)}
        )
        assert deny_row is not None
        for token in (first.token, winners[0].token):
            identified = await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {token}"})
            )
            assert identified.principal is None
