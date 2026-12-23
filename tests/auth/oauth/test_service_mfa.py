"""OAuthService interaction with MFA second-factor checks, managed role sync, and LoginRefused."""

from __future__ import annotations

import base64
import hashlib
import hmac
import struct
import time
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from beanie._rights import Right
from beanie.auth import (
    Auth,
    AuthResult,
    Hooks,
    Identifier,
    Identifiers,
    LinkPolicy,
    LoginRefused,
    MFARealm,
    PasswordHasher,
    Role,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth._mfa import MFA, Factor, RecoveryCode
from beanie.auth.oauth import OIDC, Assurance, Begun, OAuthService
from beanie.exceptions import OAuthError, SecondFactorRequiredError
from tests.support.auth_providers import MovableClock
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    serve_oidc,
)

pytestmark = pytest.mark.feature

BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40


class MfaMember(User):
    pass


class MfaIdentifier(Identifier):
    pass


class MfaToken(Token):
    pass


class MfaSocial(SocialAccount):
    pass


class RefusingAuth(Auth[MfaMember]):
    """An Auth subclass whose login always returns LoginRefused."""

    async def login(self, user: MfaMember, **kwargs: Any) -> LoginRefused:
        return LoginRefused()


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
    server, routing = oidc_server
    return OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
    )


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


def totp_code(secret: str, clock: MovableClock) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


async def enroll_totp(
    mfa: MFA[MfaMember], user: MfaMember, clock: MovableClock
) -> None:
    token_row = await MfaToken.find_one({"user_id": user.id})
    assert token_row is not None
    principal = AuthResult(user=user, token=token_row, method="session")
    enrollment = await mfa.begin_totp(user, principal=principal)
    await mfa.confirm_totp(user, totp_code(enrollment.secret, clock))


def build_auth(
    auth_cls: type[Auth[MfaMember]],
    provider: Any,
    clock: MovableClock,
    **extra: Any,
) -> Auth[MfaMember]:
    extra.setdefault("mfa", MFARealm.required())
    return auth_cls(
        user_model=MfaMember,
        identifier_model=MfaIdentifier,
        token_model=MfaToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        social=SocialSettings(
            social_model=MfaSocial,
            authenticators=[provider],
            link_policy=LinkPolicy(create=True, link_by_email=True),
        ),
        tokens=TokenSettings(policies={"web": Session(), "api": Session()}),
        secrets=Secrets(current=SECRET),
        **extra,
    )


async def round_trip(
    svc: OAuthService, idp: LocalOIDC, **claims: Any
) -> tuple[Begun, dict[str, str]]:
    begun = await svc.begin("fake")
    query = parse_qs(urlparse(begun.url).query)
    code = idp.authorize(
        redirect_uri=CALLBACK,
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        **claims,
    )
    return begun, {"code": code, "state": query["state"][0]}


async def first_login_and_enroll(
    provider: OIDC,
    idp: LocalOIDC,
    clock: MovableClock,
    *,
    initial_overrides: dict[str, Any] | None = None,
) -> OAuthService:
    auth = build_auth(Auth, provider, clock)
    mfa: MFA[MfaMember] = MFA(auth, issuer="Acme")
    svc = OAuthService(auth, base_url=BASE_URL)
    if initial_overrides is not None:
        idp.id_token_overrides = initial_overrides
    begun, query = await round_trip(svc, idp, sub="u-1")
    done = await svc.finish("fake", query, begun.cookie)
    assert done.issued is not None
    await enroll_totp(mfa, done.user, clock)
    clock.advance(seconds=60)
    return svc


async def test_one_factor_at_provider_is_refused_with_hint(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        MfaMember, MfaIdentifier, MfaToken, MfaSocial, Factor, RecoveryCode
    ):
        svc = await first_login_and_enroll(provider, idp, clock)
        idp.id_token_overrides = {"amr": ["pwd"]}
        begun, query = await round_trip(svc, idp, sub="u-1")
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "second factor" in str(caught.value)
        assert caught.value.beanie_hint


async def test_two_factors_without_assurance_still_requires_local_second_factor(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        MfaMember, MfaIdentifier, MfaToken, MfaSocial, Factor, RecoveryCode
    ):
        svc = await first_login_and_enroll(provider, idp, clock)
        for amr in (["pwd", "otp"], ["mfa"]):
            idp.id_token_overrides = {"amr": amr}
            begun, query = await round_trip(svc, idp, sub="u-1")
            with pytest.raises(OAuthError) as caught:
                await svc.finish("fake", query, begun.cookie)
            assert caught.value.beanie_code == "access_denied"
            assert "second factor" in str(caught.value)
            assert caught.value.beanie_hint is not None
            assert "authenticator" in caught.value.beanie_hint


async def test_assurance_below_two_factors_still_requires_local_second_factor(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    clock: MovableClock,
) -> None:
    server, routing = oidc_server
    for rule in (
        Assurance(factors=1),
        Assurance(max_age=timedelta(minutes=15)),
    ):
        limited = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=server.client_id,
            client_secret=server.client_secret,
            transport=routing,
            assurance=rule,
        )
        async with init(
            MfaMember, MfaIdentifier, MfaToken, MfaSocial, Factor, RecoveryCode
        ):
            svc = await first_login_and_enroll(
                limited,
                server,
                clock,
                initial_overrides={
                    "amr": ["pwd", "otp"],
                    "auth_time": int(time.time()),
                },
            )
            server.id_token_overrides = {
                "amr": ["pwd", "otp"],
                "auth_time": int(time.time()),
            }
            begun, query = await round_trip(svc, server, sub="u-1")
            with pytest.raises(OAuthError) as caught:
                await svc.finish("fake", query, begun.cookie)
            assert caught.value.beanie_code == "access_denied"
            assert "second factor" in str(caught.value)
            assert caught.value.beanie_hint is not None
            assert "authenticator" in caught.value.beanie_hint


async def test_two_factors_at_provider_complete_login(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    clock: MovableClock,
) -> None:
    server, routing = oidc_server
    assured = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
        assurance=Assurance(factors=2),
    )
    async with init(
        MfaMember, MfaIdentifier, MfaToken, MfaSocial, Factor, RecoveryCode
    ):
        svc = await first_login_and_enroll(
            assured,
            server,
            clock,
            initial_overrides={"amr": ["pwd", "otp"]},
        )
        server.id_token_overrides = {"amr": ["pwd", "otp"]}
        begun, query = await round_trip(svc, server, sub="u-1")
        done = await svc.finish("fake", query, begun.cookie)
        assert done.issued is not None


async def test_missing_amr_claim_when_mfa_enrolled_gives_hint(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        MfaMember, MfaIdentifier, MfaToken, MfaSocial, Factor, RecoveryCode
    ):
        svc = await first_login_and_enroll(provider, idp, clock)
        begun, query = await round_trip(svc, idp, sub="u-1")
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "second factor" in str(caught.value)
        assert caught.value.beanie_hint


# -- managed roles wait for the accepted login -------------------------------


async def test_return_stopped_by_second_factor_leaves_roles_unchanged(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    clock: MovableClock,
) -> None:
    server, routing = oidc_server
    grouped = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
        group_roles={"eng": Role(name="dev", rights={Right.READ})},
    )
    async with init(
        MfaMember, MfaIdentifier, MfaToken, MfaSocial, Factor, RecoveryCode
    ):
        svc = await first_login_and_enroll(grouped, server, clock)
        user = await MfaMember.find_one()
        assert user is not None
        await user.set({"roles": ["editor"]})
        server.id_token_overrides = {"amr": ["pwd"]}
        begun, query = await round_trip(
            svc, server, sub="u-1", extra={"groups": ["eng"]}
        )
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "second factor" in str(caught.value)
        assert caught.value.beanie_hint
        reloaded = await MfaMember.get(user.id)
        assert reloaded is not None
        assert reloaded.roles == ["editor"]


async def test_accepted_return_applies_managed_roles(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    clock: MovableClock,
) -> None:
    server, routing = oidc_server
    grouped = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=routing,
        group_roles={"eng": Role(name="dev", rights={Right.READ})},
        assurance=Assurance(factors=2),
    )
    async with init(
        MfaMember, MfaIdentifier, MfaToken, MfaSocial, Factor, RecoveryCode
    ):
        svc = await first_login_and_enroll(
            grouped,
            server,
            clock,
            initial_overrides={"amr": ["pwd", "otp"]},
        )
        user = await MfaMember.find_one()
        assert user is not None
        await user.set({"roles": ["editor"]})
        server.id_token_overrides = {"amr": ["pwd", "otp"]}
        begun, query = await round_trip(
            svc, server, sub="u-1", extra={"groups": ["eng"]}
        )
        done = await svc.finish("fake", query, begun.cookie)
        assert done.issued is not None
        reloaded = await MfaMember.get(user.id)
        assert reloaded is not None
        assert sorted(reloaded.roles) == ["dev", "editor"]


# -- LoginRefused and nested hook exceptions ---------------------------------


async def test_login_refused_by_application_is_access_denied(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        MfaMember, MfaIdentifier, MfaToken, MfaSocial, Factor, RecoveryCode
    ):
        auth = build_auth(RefusingAuth, provider, clock)
        svc = OAuthService(auth, base_url=BASE_URL)
        begun, query = await round_trip(svc, idp, sub="u-1")
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "no user may log in with this identity" in str(caught.value)
        assert caught.value.beanie_hint


async def test_nested_second_factor_error_in_on_login_hook_is_not_swallowed(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    clock: MovableClock,
) -> None:
    idp, routing = oidc_server
    assured = OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=idp.client_id,
        client_secret=idp.client_secret,
        transport=routing,
        assurance=Assurance(factors=2),
    )
    async with init(
        MfaMember, MfaIdentifier, MfaToken, MfaSocial, Factor, RecoveryCode
    ):
        seen: list[SecondFactorRequiredError] = []
        armed: list[bool] = []

        async def on_login(user: MfaMember) -> None:
            if not armed:
                return
            try:
                await auth.login(user, policy="api")
            except SecondFactorRequiredError as error:
                seen.append(error)
                raise

        auth = build_auth(Auth, assured, clock, hooks=Hooks(on_login=on_login))
        mfa: MFA[MfaMember] = MFA(auth, issuer="Acme")
        svc = OAuthService(auth, base_url=BASE_URL)
        idp.id_token_overrides = {"amr": ["pwd", "otp"]}
        begun, query = await round_trip(svc, idp, sub="u-1")
        done = await svc.finish("fake", query, begun.cookie)
        await enroll_totp(mfa, done.user, clock)
        clock.advance(seconds=60)
        armed.append(True)
        idp.id_token_overrides = {"amr": ["pwd", "otp"]}
        begun, query = await round_trip(svc, idp, sub="u-1")
        with pytest.raises(SecondFactorRequiredError) as caught:
            await svc.finish("fake", query, begun.cookie)
        (hook_error,) = seen
        assert caught.value is hook_error
