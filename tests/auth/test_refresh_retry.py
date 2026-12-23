"""RefreshRetry when a prepared access JWT expires during rotation, and concurrent revocation."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from beanie.actions import Insert, after_event
from beanie.auth import (
    AccessRefresh,
    Auth,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    MFARealm,
    PasswordHasher,
    RefreshRetry,
    Token,
    TokenSettings,
    User,
)
from tests.support.database import init, init_with_client_options
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, tzinfo=UTC)
ACCESS_TTL = timedelta(seconds=1)
STORAGE_DELAY = timedelta(seconds=2)

AFTER_INSERT: list[Callable[[], None]] = []


class RetryUser(User):
    pass


class RetryIdentifier(Identifier):
    pass


class RetryToken(Token):
    @after_event(Insert)
    def run_after_insert(self) -> None:
        if AFTER_INSERT:
            AFTER_INSERT.pop(0)()


@pytest.fixture(autouse=True)
def clear_hooks():
    AFTER_INSERT.clear()
    yield
    AFTER_INSERT.clear()


class MovableClock:
    def __init__(self, start: datetime = START) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, by: timedelta) -> None:
        self.now += by


def make_auth(
    clock: Callable[[], datetime],
    *,
    access_ttl: timedelta = ACCESS_TTL,
) -> Auth[RetryUser]:
    return Auth(
        user_model=RetryUser,
        identifier_model=RetryIdentifier,
        token_model=RetryToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.username()],
        clock=clock,
        tokens=TokenSettings(
            policies={
                "mobile": AccessRefresh(
                    access_format="jwt",
                    access_ttl=access_ttl,
                    refresh_ttl=timedelta(days=1),
                )
            },
            jwt=JWTConfig(
                secret=b"j" * 32,
                issuer="https://local.example.test",
                audience="records",
                leeway=timedelta(0),
            ),
        ),
        mfa=MFARealm.disabled(),
    )


async def login(auth: Auth[RetryUser]) -> tuple[RetryUser, Issued]:
    user = await auth.register(
        identifiers={"username": "local-reader"},
        password="a local test passphrase",
    )
    issued = await auth.login(user, policy="mobile")
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    return user, issued


async def active_refresh_tokens(
    auth: Auth[RetryUser], user: RetryUser
) -> list[Token]:
    return await auth.tokens(user, kinds=("refresh",))


async def test_a_jwt_that_ran_out_during_the_writes_asks_for_a_retry() -> None:
    auth = make_auth(
        lambda: datetime.now(UTC), access_ttl=timedelta(seconds=2)
    )
    async with init_with_client_options(
        *auth.models, client_options={"appName": unique_app_name()}
    ) as database:
        user, initial = await login(auth)
        assert initial.refresh_token is not None
        token_collection = RetryToken.get_pymongo_collection().name

        # Real storage delay on the update that revokes old access rows so
        # the prepared 2-second JWT expires before the new pair is issued.
        async with failpoint(
            database.client,
            mode={"skip": 1},
            data={
                "failCommands": ["update"],
                "namespace": f"{database.name}.{token_collection}",
                "blockConnection": True,
                "blockTimeMS": 2200,
            },
        ):
            outcome = await auth.refresh(initial.refresh_token)

        assert isinstance(outcome, RefreshRetry)
        kept = await auth.lookup(initial.refresh_token)
        assert kept is not None
        assert kept.used_at is None
        assert len(await active_refresh_tokens(auth, user)) == 1

        retried = await auth.refresh(initial.refresh_token)
        assert isinstance(retried, Issued)
        assert retried.expires_at is not None
        assert retried.expires_at > datetime.now(UTC)
        assert await auth.principal_for_jwt(retried.token) is not None
        spent = await auth.lookup(initial.refresh_token)
        assert spent is not None
        assert spent.used_at is not None


async def test_a_pair_that_ran_out_before_the_return_asks_for_a_retry() -> (
    None
):
    clock = MovableClock()
    auth = make_auth(clock)
    async with init(*auth.models):
        user, initial = await login(auth)
        assert initial.refresh_token is not None

        AFTER_INSERT.append(lambda: clock.advance(STORAGE_DELAY))

        outcome = await auth.refresh(initial.refresh_token)

        assert isinstance(outcome, RefreshRetry)
        kept = await auth.lookup(initial.refresh_token)
        assert kept is not None
        assert kept.used_at is None
        active = await active_refresh_tokens(auth, user)
        assert [row.id for row in active] == [kept.id]


async def test_a_login_revoked_during_the_rotation_is_not_restored(
    cli,
) -> None:
    auth = make_auth(lambda: datetime.now(UTC))
    async with init_with_client_options(
        *auth.models, client_options={"appName": unique_app_name()}
    ) as database:
        user, initial = await login(auth)
        assert initial.refresh_token is not None
        token_collection = RetryToken.get_pymongo_collection().name
        async with failpoint(
            database.client,
            mode={"skip": 1},
            data={
                "failCommands": ["update"],
                "namespace": f"{database.name}.{token_collection}",
                "blockConnection": True,
                "blockTimeMS": 1200,
            },
        ):

            async def revoke_mid_flight() -> None:
                await asyncio.sleep(0.2)
                await cli[database.name][token_collection].update_many(
                    {"user_id": user.id},
                    {"$set": {"revoked_at": datetime.now(UTC)}},
                )

            outcome, _ = await asyncio.gather(
                auth.refresh(initial.refresh_token),
                revoke_mid_flight(),
            )

        assert outcome is None
        assert await auth.lookup(initial.refresh_token) is None
        assert await active_refresh_tokens(auth, user) == []


async def test_a_login_revoked_after_signing_gets_no_pair(cli) -> None:
    auth = make_auth(lambda: datetime.now(UTC))
    async with init_with_client_options(
        *auth.models, client_options={"appName": unique_app_name()}
    ) as database:
        user, initial = await login(auth)
        assert initial.refresh_token is not None
        token_collection = RetryToken.get_pymongo_collection().name
        async with failpoint(
            database.client,
            mode={"times": 1},
            data={
                "failCommands": ["update"],
                "namespace": f"{database.name}.{token_collection}",
                "blockConnection": True,
                "blockTimeMS": 400,
            },
        ):

            async def revoke_before_mark() -> None:
                await asyncio.sleep(0.05)
                await cli[database.name][token_collection].update_many(
                    {"user_id": user.id},
                    {"$set": {"revoked_at": datetime.now(UTC)}},
                )

            outcome, _ = await asyncio.gather(
                auth.refresh(initial.refresh_token),
                revoke_before_mark(),
            )

        assert outcome is None
        assert await active_refresh_tokens(auth, user) == []


async def test_the_give_back_works_with_a_clock_that_has_microseconds() -> (
    None
):
    clock = MovableClock(START + timedelta(microseconds=123456))
    auth = make_auth(clock)
    async with init(*auth.models):
        user, initial = await login(auth)
        assert initial.refresh_token is not None

        AFTER_INSERT.append(lambda: clock.advance(STORAGE_DELAY))

        outcome = await auth.refresh(initial.refresh_token)

        assert isinstance(outcome, RefreshRetry)
        kept = await auth.lookup(initial.refresh_token)
        assert kept is not None
        assert kept.used_at is None
        assert [row.id for row in await active_refresh_tokens(auth, user)] == [
            kept.id
        ]

        retried = await auth.refresh(initial.refresh_token)
        assert isinstance(retried, Issued)
        assert retried.refresh_token is not None
        assert retried.refresh_token != initial.refresh_token
        assert await auth.principal_for_jwt(retried.token) is not None
