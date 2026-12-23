"""Offboarding: disabling a user ends all credentials immediately; revoke_all ends them permanently."""

import base64
from datetime import UTC, datetime, timedelta

import pytest

from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Bearer,
    BearerTransport,
    CookieTransport,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    JWTStrategy,
    LoginRefused,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    Session,
    SessionStrategy,
    Token,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.keys import KeyRing, SigningKey
from tests.support.database import init

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
PASSWORD = "a long enough password"
ISSUER = "https://api.example.com"
CORPORATE_SESSION = Session(
    idle=timedelta(minutes=15), absolute=timedelta(hours=8)
)
CORPORATE_ACCESS = timedelta(minutes=5)


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def auth(clock: Clock):
    instance = Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        tokens=TokenSettings(
            jwt=JWTConfig(
                keys=KeyRing(SigningKey.generate(kid="k1")),
                issuer=ISSUER,
                audience="api",
            ),
            policies={
                "web": CORPORATE_SESSION,
                "api": Bearer(),
                "opaque": AccessRefresh(access_ttl=CORPORATE_ACCESS),
                "mobile": AccessRefresh(
                    access_format="jwt", access_ttl=CORPORATE_ACCESS
                ),
            },
            backends=[
                Backend(CookieTransport("sid"), SessionStrategy()),
                Backend(BearerTransport(), TokenStrategy()),
                Backend(BearerTransport(), JWTStrategy()),
                Backend(BasicTransport(), BasicStrategy()),
            ],
        ),
        mfa=MFARealm.disabled(),
    )
    async with init(*instance.models):
        yield instance


@pytest.fixture
async def ann(auth: Auth[Account]) -> Account:
    return await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )


def cookie(token: str) -> RequestInfo:
    return RequestInfo(cookies={"sid": token})


def bearer(token: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": f"Bearer {token}"})


async def disable(user: Account) -> None:
    await user.set({Account.is_active: False})


async def enable(user: Account) -> None:
    await user.set({Account.is_active: True})


async def test_a_session_stops_at_once(
    auth: Auth[Account], ann: Account
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    assert (await auth.identify(cookie(issued.token))).principal is not None
    await disable(ann)
    assert (await auth.identify(cookie(issued.token))).principal is None


async def test_an_api_token_stops_at_once(
    auth: Auth[Account], ann: Account
) -> None:
    issued = await auth.login(ann, policy="api")
    assert isinstance(issued, Issued)
    assert (await auth.identify(bearer(issued.token))).principal is not None
    await disable(ann)
    assert (await auth.identify(bearer(issued.token))).principal is None


async def test_an_opaque_access_token_stops_at_once(
    auth: Auth[Account], ann: Account
) -> None:
    issued = await auth.login(ann, policy="opaque")
    assert isinstance(issued, Issued)
    assert (await auth.identify(bearer(issued.token))).principal is not None
    await disable(ann)
    assert (await auth.identify(bearer(issued.token))).principal is None


async def test_a_jwt_access_token_stops_at_once_without_the_deny_list(
    auth: Auth[Account], ann: Account
) -> None:
    issued = await auth.login(ann, policy="mobile")
    assert isinstance(issued, Issued)
    assert (await auth.identify(bearer(issued.token))).principal is not None
    await disable(ann)
    assert (await auth.identify(bearer(issued.token))).principal is None


@pytest.mark.parametrize("policy", ["opaque", "mobile"])
async def test_a_refresh_token_gives_nothing_to_a_disabled_person(
    auth: Auth[Account], ann: Account, policy: str
) -> None:
    issued = await auth.login(ann, policy=policy)
    assert isinstance(issued, Issued)
    assert issued.refresh_token is not None
    await disable(ann)
    assert await auth.refresh(issued.refresh_token) is None


async def test_a_disabled_person_cannot_log_in_with_the_password(
    auth: Auth[Account], ann: Account
) -> None:
    await disable(ann)
    assert await auth.authenticate("ann@example.com", PASSWORD) is None


async def test_a_disabled_person_cannot_use_basic_auth(
    auth: Auth[Account], ann: Account
) -> None:
    await disable(ann)
    header = base64.b64encode(f"ann@example.com:{PASSWORD}".encode()).decode()
    request = RequestInfo(headers={"authorization": f"Basic {header}"})
    assert (await auth.identify(request)).principal is None


async def test_a_disabled_person_cannot_get_new_credentials(
    auth: Auth[Account], ann: Account
) -> None:
    await disable(ann)
    for policy in ("web", "api", "opaque", "mobile"):
        assert await auth.login(ann, policy=policy) == LoginRefused()


async def test_enabling_again_brings_back_a_credential_that_was_not_ended(
    auth: Auth[Account], ann: Account
) -> None:
    issued = await auth.login(ann, policy="api")
    assert isinstance(issued, Issued)
    await disable(ann)
    assert (await auth.identify(bearer(issued.token))).principal is None
    await enable(ann)
    assert (await auth.identify(bearer(issued.token))).principal is not None


async def test_revoke_all_ends_every_stored_credential_for_good(
    auth: Auth[Account], ann: Account
) -> None:
    web = await auth.login(ann, policy="web")
    api = await auth.login(ann, policy="api")
    opaque = await auth.login(ann, policy="opaque")
    assert isinstance(web, Issued)
    assert isinstance(api, Issued)
    assert isinstance(opaque, Issued)
    assert opaque.refresh_token is not None
    await disable(ann)
    ended = await auth.revoke_all(ann)
    assert ended >= 4
    await enable(ann)
    assert (await auth.identify(cookie(web.token))).principal is None
    assert (await auth.identify(bearer(api.token))).principal is None
    assert (await auth.identify(bearer(opaque.token))).principal is None
    assert await auth.refresh(opaque.refresh_token) is None


async def test_an_idle_session_ends_after_the_idle_time(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    clock.now += timedelta(minutes=16)
    assert (await auth.identify(cookie(issued.token))).principal is None


async def test_a_busy_session_ends_at_the_absolute_limit(
    auth: Auth[Account], ann: Account, clock: Clock
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    for _ in range(40):
        clock.now += timedelta(minutes=14)
        if (await auth.identify(cookie(issued.token))).principal is None:
            break
    assert clock.now - START <= timedelta(hours=8, minutes=14)
    assert (await auth.identify(cookie(issued.token))).principal is None


@pytest.mark.parametrize("policy", ["opaque", "mobile"])
async def test_an_access_token_lives_five_minutes_in_the_corporate_policy(
    auth: Auth[Account], ann: Account, clock: Clock, policy: str
) -> None:
    issued = await auth.login(ann, policy=policy)
    assert isinstance(issued, Issued)
    clock.now += timedelta(minutes=4)
    assert (await auth.identify(bearer(issued.token))).principal is not None
    clock.now += timedelta(minutes=4)
    assert (await auth.identify(bearer(issued.token))).principal is None
