"""
Provider logout and the local JWT access tokens (Q896 B, Q948 B, Q971 A).

With the deny list on (`Auth(tokens=TokenSettings(jwt_revoked_model=...))`) a
back-channel logout ends every JWT access token of the provider sign-in it
names (the family of the app session), however many were issued, and leaves a
separate sign-in alone. Without the deny list nothing changes.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from joserfc import jwt as joserfc_jwt
from pymongo.errors import PyMongoError

from beanie._time import as_utc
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
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    RevokedJWT,
    Secrets,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    UsedLogoutToken,
    User,
)
from beanie.auth._jwt import decode, encode
from beanie.auth.oauth import OIDC, OAuthService
from beanie.exceptions import BeanieError, OAuthError
from tests.support.auth_providers import MovableClock
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    serve_oidc,
)

pytestmark = pytest.mark.feature

EVENT = "http://schemas.openid.net/event/backchannel-logout"
BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40
ACCESS = timedelta(minutes=20)
REFRESH = timedelta(minutes=5)


class JwtFamilyMember(User):
    pass


class JwtFamilyIdentifier(Identifier):
    pass


class JwtFamilyToken(Token):
    pass


class JwtFamilySocial(SocialAccount):
    pass


class JwtFamilyRevoked(RevokedJWT):
    pass


class JwtFamilyUsedLogout(UsedLogoutToken):
    pass


def make_auth(
    provider: OIDC,
    clock: MovableClock,
    *,
    auth_class: type[Auth[JwtFamilyMember]] = Auth,
    jwt_revoked_model: type[RevokedJWT] | None = None,
) -> Auth[JwtFamilyMember]:
    return auth_class(
        user_model=JwtFamilyMember,
        identifier_model=JwtFamilyIdentifier,
        token_model=JwtFamilyToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        mfa=MFARealm.disabled(),
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(
            jwt=JWTConfig(secret=SECRET, issuer=ISSUER, audience="api"),
            policies={
                "mobile": AccessRefresh(
                    access_ttl=ACCESS,
                    refresh_ttl=REFRESH,
                    access_format="jwt",
                )
            },
            backends=[Backend(BearerTransport(), JWTStrategy())],
            jwt_revoked_model=jwt_revoked_model,
        ),
        social=SocialSettings(
            social_model=JwtFamilySocial,
            authenticators=[provider],
            link_policy=LinkPolicy(create=True, link_by_email=True),
            logout_jti_model=JwtFamilyUsedLogout,
        ),
    )


@pytest.fixture
async def oidc_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path) as pair:
        yield pair


@pytest.fixture
def idp(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LocalOIDC:
    return oidc_server[0]


@pytest.fixture
def provider(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> OIDC:
    server, transport = oidc_server
    return OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
    )


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


@pytest.fixture
async def denying(
    provider: OIDC, clock: MovableClock
) -> AsyncIterator[tuple[Auth[JwtFamilyMember], OAuthService]]:
    """An Auth with the deny list on, and its service."""
    auth = make_auth(provider, clock, jwt_revoked_model=JwtFamilyRevoked)
    async with init(*auth.models):
        yield auth, OAuthService(auth, base_url=BASE_URL)


@pytest.fixture
async def plain(
    provider: OIDC, clock: MovableClock
) -> AsyncIterator[tuple[Auth[JwtFamilyMember], OAuthService]]:
    """An Auth with no deny list, and its service."""
    auth = make_auth(provider, clock)
    async with init(*auth.models):
        yield auth, OAuthService(auth, base_url=BASE_URL)


async def sign_in(
    service: OAuthService, idp: LocalOIDC, **extra: Any
) -> Issued:
    begun = await service.begin("fake", policy="mobile")
    query = parse_qs(urlparse(begun.url).query)
    code = idp.authorize(
        redirect_uri=CALLBACK,
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        extra=extra,
    )
    done = await service.finish(
        "fake", {"code": code, "state": query["state"][0]}, begun.cookie
    )
    assert done.issued is not None
    return done.issued


def logout_token(idp: LocalOIDC, **more: Any) -> str:
    now = int(time.time())
    body: dict[str, Any] = {
        "iss": ISSUER,
        "aud": idp.client_id,
        "iat": now,
        "exp": now + 120,
        "jti": "jti-1",
        "sub": "u-1",
        "sid": "sid-1",
        "events": {EVENT: {}},
    }
    body.update(more)
    body = {key: value for key, value in body.items() if value is not None}
    return joserfc_jwt.encode({"alg": "RS256", "kid": idp.kid}, body, idp.key)


async def works(auth: Auth[JwtFamilyMember], token: str) -> bool:
    found = await auth.identify(
        RequestInfo(headers={"authorization": f"Bearer {token}"})
    )
    return found.principal is not None


async def two_tokens(
    auth: Auth[JwtFamilyMember],
    service: OAuthService,
    idp: LocalOIDC,
    **extra: Any,
) -> tuple[Issued, Issued]:
    """Two JWT access tokens of ONE provider sign-in: the first one and the
    one a refresh gave."""
    first = await sign_in(service, idp, **extra)
    assert first.refresh_token is not None
    second = await auth.refresh(first.refresh_token)
    assert isinstance(second, Issued)
    assert first.token != second.token
    return first, second


async def test_both_jwts_of_one_sign_in_stop_and_another_sign_in_stays(
    denying: tuple[Auth[JwtFamilyMember], OAuthService], idp: LocalOIDC
) -> None:
    auth, service = denying
    one, one_again = await two_tokens(auth, service, idp, sid="sid-1")
    other = await sign_in(service, idp, sid="sid-2")
    assert await works(auth, one.token)
    assert await works(auth, one_again.token)
    await service.backchannel_logout("fake", logout_token(idp))
    assert not await works(auth, one.token)
    assert not await works(auth, one_again.token)
    assert await works(auth, other.token)


async def test_a_sub_only_logout_stops_every_sign_in_of_the_person(
    denying: tuple[Auth[JwtFamilyMember], OAuthService], idp: LocalOIDC
) -> None:
    auth, service = denying
    one = await sign_in(service, idp, sid="sid-1")
    other = await sign_in(service, idp, sid="sid-2")
    await service.backchannel_logout("fake", logout_token(idp, sid=None))
    assert not await works(auth, one.token)
    assert not await works(auth, other.token)


async def test_the_logout_still_finds_the_sign_in_after_its_refresh_ended(
    denying: tuple[Auth[JwtFamilyMember], OAuthService],
    clock: MovableClock,
    idp: LocalOIDC,
) -> None:
    auth, service = denying
    one = await sign_in(service, idp, sid="sid-1")
    other = await sign_in(service, idp, sid="sid-2")
    clock.advance(minutes=10)  # refresh (5) is over, access (20) not
    assert one.refresh_token is not None
    assert await auth.refresh(one.refresh_token) is None
    assert await works(auth, one.token)
    await service.backchannel_logout("fake", logout_token(idp))
    assert not await works(auth, one.token)
    assert await works(auth, other.token)


async def test_a_refresh_keeps_the_sign_in_known_until_its_new_jwt_ends(
    denying: tuple[Auth[JwtFamilyMember], OAuthService],
    clock: MovableClock,
    idp: LocalOIDC,
) -> None:
    auth, service = denying
    first = await sign_in(service, idp, sid="sid-1")
    assert first.refresh_token is not None
    clock.advance(minutes=4)
    later = await auth.refresh(first.refresh_token)
    assert isinstance(later, Issued)
    clock.advance(minutes=17)  # the first JWT is over, the later not
    assert not await works(auth, first.token)
    assert await works(auth, later.token)
    await service.backchannel_logout("fake", logout_token(idp))
    assert not await works(auth, later.token)


async def test_the_refresh_deadline_stays_what_it_was(
    denying: tuple[Auth[JwtFamilyMember], OAuthService], idp: LocalOIDC
) -> None:
    auth, service = denying
    issued = await sign_in(service, idp, sid="sid-1")
    before = await JwtFamilyToken.find({"kind": "refresh"}).to_list()
    await service.backchannel_logout("fake", logout_token(idp))
    assert not await works(auth, issued.token)
    after = await JwtFamilyToken.find({"kind": "refresh"}).to_list()
    assert [r.expires_at for r in after] == [r.expires_at for r in before]
    assert [as_utc(r.expires_at) for r in after] == [issued.refresh_expires_at]


async def test_a_jwt_still_accepted_for_the_leeway_is_stopped_too(
    denying: tuple[Auth[JwtFamilyMember], OAuthService],
    clock: MovableClock,
    idp: LocalOIDC,
) -> None:
    auth, service = denying
    assert auth.jwt is not None
    issued = await sign_in(service, idp, sid="sid-1")
    clock.now += ACCESS + auth.jwt.leeway / 2  # past exp, inside the leeway
    assert await works(auth, issued.token)
    await service.backchannel_logout("fake", logout_token(idp))
    assert not await works(auth, issued.token)


async def test_an_individual_revocation_still_works_beside_the_family(
    denying: tuple[Auth[JwtFamilyMember], OAuthService], idp: LocalOIDC
) -> None:
    auth, service = denying
    one, one_again = await two_tokens(auth, service, idp, sid="sid-1")
    assert await auth.revoke_jwt(one.token) is True
    assert not await works(auth, one.token)
    assert await works(auth, one_again.token)


async def test_without_the_deny_list_a_logout_leaves_the_jwts_to_expire(
    plain: tuple[Auth[JwtFamilyMember], OAuthService], idp: LocalOIDC
) -> None:
    auth, service = plain
    one, one_again = await two_tokens(auth, service, idp, sid="sid-1")
    ended = await service.backchannel_logout("fake", logout_token(idp))
    assert ended == 2  # the refresh tokens of the login, as before
    assert await works(auth, one.token)
    assert await works(auth, one_again.token)


def test_without_the_deny_list_no_model_is_added(
    plain: tuple[Auth[JwtFamilyMember], OAuthService],
) -> None:
    auth, _ = plain
    assert auth.models == [
        JwtFamilyMember,
        JwtFamilyIdentifier,
        JwtFamilyToken,
        JwtFamilySocial,
        JwtFamilyUsedLogout,
    ]


async def refuse_writes(collection: Any, rule: dict[str, Any]) -> None:
    """The collection refuses what `rule` does not match, with a document
    validator: a real answer of the real server, scoped to this test's own DB."""
    await collection.database.command(
        {
            "collMod": collection.name,
            "validator": rule,
            "validationLevel": "strict",
        }
    )


async def accept_writes(collection: Any) -> None:
    await collection.database.command(
        {"collMod": collection.name, "validator": {}, "validationLevel": "off"}
    )


@pytest.mark.parametrize("failing", ["the family state", "the token rows"])
async def test_a_logout_that_failed_in_the_middle_works_when_sent_again(
    denying: tuple[Auth[JwtFamilyMember], OAuthService],
    idp: LocalOIDC,
    failing: str,
) -> None:
    auth, service = denying
    one = await sign_in(service, idp, sid="sid-1")
    other = await sign_in(service, idp, sid="sid-2")
    token = logout_token(idp)
    if failing == "the family state":
        target: Any = JwtFamilyRevoked
        rule: dict[str, Any] = {"jti": {"$exists": False}}
    else:
        target = JwtFamilyToken
        rule = {"revoked_at": None}
    collection = target.get_pymongo_collection()
    await refuse_writes(collection, rule)
    try:
        with pytest.raises((BeanieError, PyMongoError)):
            await service.backchannel_logout("fake", token)
    finally:
        await accept_writes(collection)
    assert await JwtFamilyUsedLogout.find_all().count() == 0

    ended = await service.backchannel_logout("fake", token)

    assert ended >= 1
    assert not await works(auth, one.token)
    assert await works(auth, other.token)
    assert await JwtFamilyUsedLogout.find_all().count() == 1
    assert one.refresh_token is not None
    assert await auth.refresh(one.refresh_token) is None


async def test_a_logout_sent_again_after_it_finished_is_refused(
    denying: tuple[Auth[JwtFamilyMember], OAuthService], idp: LocalOIDC
) -> None:
    _, service = denying
    await sign_in(service, idp, sid="sid-1")
    token = logout_token(idp)
    await service.backchannel_logout("fake", token)
    with pytest.raises(OAuthError, match="used before"):
        await service.backchannel_logout("fake", token)


# -- a refresh and a logout at the same moment (the deny row must not be short)


class HookedAuth(Auth[JwtFamilyMember]):
    """An Auth whose test says what happens at the two points where a refresh
    and a logout can meet: just before the stored tokens of the logout are
    revoked, and just before a refresh hands out its new pair. Each hook runs
    once."""

    before_revoke: Callable[[], Awaitable[None]] | None = None
    before_issue: Callable[[], Awaitable[None]] | None = None

    async def _revoke_where(self, query: dict[str, Any]) -> int:
        hook, self.before_revoke = self.before_revoke, None
        if hook is not None:
            await hook()
        return await super()._revoke_where(query)

    async def _issue_pair(self, *args: Any, **kwargs: Any) -> Issued:
        hook, self.before_issue = self.before_issue, None
        if hook is not None:
            await hook()
        return await super()._issue_pair(*args, **kwargs)


@pytest.fixture
async def hooked(
    provider: OIDC, clock: MovableClock
) -> AsyncIterator[tuple[HookedAuth, OAuthService]]:
    auth = make_auth(
        provider,
        clock,
        auth_class=HookedAuth,
        jwt_revoked_model=JwtFamilyRevoked,
    )
    assert isinstance(auth, HookedAuth)
    async with init(*auth.models):
        yield auth, OAuthService(auth, base_url=BASE_URL)


async def deny_end(auth: Auth[JwtFamilyMember], token: str) -> tuple[Any, Any]:
    """When the deny row of the family of this JWT goes away, and when the
    family itself is no longer accepted (the end of its last JWT plus the
    leeway)."""
    from beanie.auth._models import _ProviderFamily

    assert auth.jwt is not None
    family = decode(auth.jwt, token, auth._now())["sid"]
    row = await JwtFamilyRevoked.find_one({"jti": f"family:{family}"})
    known = await _ProviderFamily.find_one({"family": family})
    assert known is not None
    return (
        as_utc(row.expires_at) if row is not None else None,
        as_utc(known.expires_at),
    )


async def test_a_retry_after_a_refresh_extends_the_deny_row(
    denying: tuple[Auth[JwtFamilyMember], OAuthService],
    clock: MovableClock,
    idp: LocalOIDC,
) -> None:
    auth, service = denying
    first = await sign_in(service, idp, sid="sid-1")
    assert first.refresh_token is not None
    token = logout_token(idp)
    clock.advance(minutes=4)
    collection = JwtFamilyToken.get_pymongo_collection()
    await refuse_writes(collection, {"revoked_at": None})
    try:
        with pytest.raises((BeanieError, PyMongoError)):
            await service.backchannel_logout("fake", token)
    finally:
        await accept_writes(collection)
    await auth.refresh(first.refresh_token)

    await service.backchannel_logout("fake", token)

    ends, family_ends = await deny_end(auth, first.token)
    assert ends == family_ends


async def test_a_refresh_inside_the_logout_leaves_no_jwt_outside_the_deny_row(
    hooked: tuple[HookedAuth, OAuthService],
    clock: MovableClock,
    idp: LocalOIDC,
) -> None:
    auth, service = hooked
    first = await sign_in(service, idp, sid="sid-1")
    assert first.refresh_token is not None
    clock.advance(minutes=4)
    refreshed: list[Any] = []

    async def refresh_now() -> None:
        refreshed.append(await auth.refresh(first.refresh_token or ""))

    auth.before_revoke = refresh_now
    await service.backchannel_logout("fake", logout_token(idp))

    assert len(refreshed) == 1
    ends, family_ends = await deny_end(auth, first.token)
    assert ends == family_ends
    for issued in refreshed:
        if isinstance(issued, Issued):
            assert not await works(auth, issued.token)


async def test_a_refresh_that_a_logout_overtakes_hands_out_nothing(
    hooked: tuple[HookedAuth, OAuthService], idp: LocalOIDC
) -> None:
    auth, service = hooked
    first = await sign_in(service, idp, sid="sid-1")
    assert first.refresh_token is not None
    token = logout_token(idp)

    async def logout_now() -> None:
        await service.backchannel_logout("fake", token)

    auth.before_issue = logout_now
    result = await auth.refresh(first.refresh_token)

    assert result is None
    live = await JwtFamilyToken.find(
        {"kind": "refresh", "revoked_at": None}
    ).count()
    assert live == 0


async def test_jwt_without_sid_claim_works_and_revokes_by_jti_with_deny_list(
    denying: tuple[Auth[JwtFamilyMember], OAuthService],
    clock: MovableClock,
    idp: LocalOIDC,
) -> None:
    auth, service = denying
    assert auth.jwt is not None
    await sign_in(service, idp, sid="sid-1")
    user = await JwtFamilyMember.find_one()
    assert user is not None
    now = int(clock.now.timestamp())
    token = encode(
        auth.jwt,
        {
            "iss": auth.jwt.issuer,
            "sub": str(user.id),
            "aud": auth.jwt.audience,
            "iat": now,
            "exp": now + 600,
            "jti": "jti-without-sid",
            "client_id": "mobile",
        },
    )
    assert await works(auth, token)
    assert await auth.revoke_jwt(token) is True
    assert not await works(auth, token)
