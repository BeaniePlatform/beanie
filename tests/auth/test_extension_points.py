"""Auth extension point protocols, text-not-list checks, and warning-filter preservation."""

import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from joserfc.jwk import ECKey, OKPKey, RSAKey
from pydantic import ValidationError

from beanie.auth import (
    Auth,
    Backend,
    BasicTransport,
    BearerTransport,
    BrowserSettings,
    CookieTransport,
    HeaderTransport,
    Identifier,
    Identifiers,
    MFARealm,
    Role,
    SocialSettings,
    Token,
    User,
)
from beanie.auth._backends import challenge
from beanie.auth._same_origin import check_allowed_origins
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.keys import SigningKey
from beanie.auth.oauth import OIDC, GitHub
from beanie.exceptions import AuthSetupError, BeanieError, JWTSetupError
from tests.support.auth_providers import LocalIdP, ProviderClock, serve_idp

pytestmark = pytest.mark.unit

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)


class Member(User):
    pass


class MemberIdentifier(Identifier):
    pass


class MemberToken(Token):
    pass


def make_auth(**extra: Any) -> Auth[Member]:
    extra.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        clock=lambda: START,
        **extra,
    )


@dataclass(frozen=True, slots=True)
class GoodStrategy:
    async def identify(self, auth: Any, credential: Any, request: Any) -> Any:
        return None


@dataclass(frozen=True, slots=True)
class GoodTransport:
    scheme: str = "bearer"

    def extract(self, request: Any) -> Any:
        return None


class PlainProvider:
    name = "plain"
    redirect = False
    logout = False

    async def identify(self, proof: Any) -> Any:
        return None


def assert_refused(build: Callable[[], Any], *words: str) -> AuthSetupError:
    with pytest.raises(AuthSetupError) as caught:
        build()
    error = caught.value
    assert isinstance(error, BeanieError)
    assert error.beanie_hint
    text = str(error)
    for word in words:
        assert word in text, (word, text)
    return error


# -- Backend, Strategy, Transport, Authorizer, Authenticator protocols -------


@pytest.mark.parametrize(
    "transport, scheme",
    [
        (CookieTransport("sid"), "cookie"),
        (BearerTransport(), "bearer"),
        (BasicTransport(), "basic"),
        (HeaderTransport("X-API-Key"), "header"),
    ],
)
def test_builtin_transports_declare_scheme_and_default_backends_build(
    transport: Any, scheme: str
) -> None:
    assert transport.scheme == scheme
    auth = make_auth()
    assert [type(b.transport) for b in auth.backends] == [
        CookieTransport,
        BearerTransport,
    ]
    Backend(GoodTransport(), GoodStrategy())


def test_backend_refuses_incomplete_strategy_or_transport() -> None:
    @dataclass(frozen=True, slots=True)
    class EmptyStrategy:
        pass

    @dataclass(frozen=True, slots=True)
    class TextIdentify:
        identify: str = "later"

    @dataclass(frozen=True, slots=True)
    class LegacyStrategy:
        async def principal(
            self, auth: Any, credential: Any, request: Any
        ) -> Any:
            return None

    @dataclass(frozen=True, slots=True)
    class NoScheme:
        def extract(self, request: Any) -> Any:
            return None

    @dataclass(frozen=True, slots=True)
    class NoExtract:
        scheme: str = "bearer"

    empty: Any = EmptyStrategy()
    text_id: Any = TextIdentify()
    legacy: Any = LegacyStrategy()
    cls_obj: Any = GoodStrategy
    no_scheme: Any = NoScheme()
    no_extract: Any = NoExtract()

    assert_refused(lambda: Backend(GoodTransport(), empty), "identify")
    assert_refused(lambda: Backend(GoodTransport(), text_id), "identify")
    err = assert_refused(lambda: Backend(GoodTransport(), legacy), "identify")
    assert "Identified" in err.beanie_hint
    assert_refused(lambda: Backend(GoodTransport(), cls_obj), "GoodStrategy")
    assert_refused(
        lambda: Backend(no_scheme, GoodStrategy()), "scheme", "NoScheme"
    )
    assert_refused(lambda: Backend(no_extract, GoodStrategy()), "extract")

    for bad_scheme in ("", None, 3):

        @dataclass(frozen=True, slots=True)
        class BadScheme:
            scheme: object = bad_scheme

            def extract(self, request: Any) -> Any:
                return None

        bad_t: Any = BadScheme()
        assert_refused(lambda t=bad_t: Backend(t, GoodStrategy()), "scheme")


def test_custom_transport_sets_challenge_by_scheme() -> None:
    assert (
        challenge([Backend(GoodTransport("bearer"), GoodStrategy())])
        == "Bearer"
    )
    assert (
        challenge([Backend(GoodTransport("basic"), GoodStrategy())]) == "Basic"
    )
    assert (
        challenge([Backend(GoodTransport("cookie"), GoodStrategy())])
        == "Session"
    )


def test_authorizer_and_authenticator_protocol_checks() -> None:
    class BadAuthorizer:
        def kan(self, subject: Any, permission: str, obj: Any = None) -> bool:
            return True

    class MinimalAuthorizer:
        def can(self, subject: Any, permission: str, obj: Any = None) -> bool:
            return True

    assert_refused(lambda: make_auth(authorizer=BadAuthorizer()), "can")
    assert_refused(
        lambda: make_auth(authorizer=MinimalAuthorizer()), "is_administrator"
    )

    class Nameless:
        async def identify(self, proof: Any) -> Any:
            return None

    class Mute:
        name = "mute"

    class Duplicate(PlainProvider):
        name = "same"

    assert_refused(
        lambda: make_auth(social=SocialSettings(authenticators=[Nameless()])),
        "name",
    )
    assert_refused(
        lambda: make_auth(social=SocialSettings(authenticators=[Mute()])),
        "identify",
    )
    assert_refused(
        lambda: make_auth(
            social=SocialSettings(authenticators=[Duplicate(), Duplicate()])
        ),
        "same",
    )


def test_authenticator_redirect_and_logout_markers() -> None:
    assert make_auth(
        social=SocialSettings(authenticators=[PlainProvider()])
    ).authenticators

    class SilentRedirect(PlainProvider):
        redirect: Any = None

        async def start(self, redirect_uri: str) -> Any:
            return None

    class NoRedirectMarker:
        name = "nomark"
        logout = False

        async def identify(self, proof: Any) -> Any:
            return None

        async def start(self, redirect_uri: str) -> Any:
            return None

    class RedirectNoStart(PlainProvider):
        redirect = True

    class HiddenLogout(PlainProvider):
        logout: Any = None

        async def logout_request(self, token: str) -> Any:
            return None

    class LogoutNoMethod(PlainProvider):
        logout = True

    class FullProvider(PlainProvider):
        redirect = True
        logout = True

        async def start(self, redirect_uri: str) -> Any:
            return None

        async def logout_request(self, token: str) -> Any:
            return None

    assert_refused(
        lambda: make_auth(
            social=SocialSettings(authenticators=[NoRedirectMarker()])
        ),
        "redirect",
    )
    assert_refused(
        lambda: make_auth(
            social=SocialSettings(authenticators=[SilentRedirect()])
        ),
        "redirect",
    )
    assert_refused(
        lambda: make_auth(
            social=SocialSettings(authenticators=[RedirectNoStart()])
        ),
        "start",
    )
    for bad_bool in ("yes", 1):

        class NonBoolRedirect(PlainProvider):
            redirect: Any = bad_bool

        assert_refused(
            lambda p=NonBoolRedirect: make_auth(
                social=SocialSettings(authenticators=[p()])
            ),
            "redirect",
        )
    assert_refused(
        lambda: make_auth(
            social=SocialSettings(authenticators=[HiddenLogout()])
        ),
        "logout",
    )
    assert_refused(
        lambda: make_auth(
            social=SocialSettings(authenticators=[LogoutNoMethod()])
        ),
        "logout_request",
    )

    assert OIDC.redirect is True
    assert OIDC.logout is True
    assert GitHub.redirect is True
    assert GitHub.logout is False
    full_auth = make_auth(
        social=SocialSettings(authenticators=[FullProvider()])
    )
    assert [a.name for a in full_auth.authenticators] == ["plain"]


# -- text-not-list checks ----------------------------------------------------


def test_text_passed_where_sequence_expected_is_refused() -> None:
    bad_fields: Any = "company"
    with pytest.raises(AuthSetupError, match="public_fields must be a list"):
        FastAPIAuth(make_auth(), public_fields=bad_fields)

    bad_origins: Any = "https://a.example"
    with pytest.raises(
        ValidationError,
        match=r"allowed_origins\s+Input should be a valid tuple",
    ):
        BrowserSettings(allowed_origins=bad_origins)
    with pytest.raises(AuthSetupError, match="allowed_origins must be a list"):
        check_allowed_origins(bad_origins)

    bad_policies: Any = "web"
    with pytest.raises(AuthSetupError, match="policies must be a list"):
        FastAPIAuth(make_auth()).router(policies=bad_policies)

    adapter = FastAPIAuth(
        make_auth(),
        public_fields=("company",),
        browser_settings=BrowserSettings(
            allowed_origins=("https://a.example",)
        ),
    )
    assert adapter.public_fields == ("company",)
    assert check_allowed_origins({"https://a.example"}) == (
        "https://a.example",
    )
    assert Role(name="empty").rights == frozenset()
    assert adapter.router() is not None


# -- warning filter preservation during key loading and JWKS verification ----


class ApplicationWarning(UserWarning):
    pass


def warn_application() -> None:
    warnings.warn(
        "Synthetic application warning", ApplicationWarning, stacklevel=1
    )


@contextmanager
def watched() -> Iterator[list[warnings.WarningMessage]]:
    with warnings.catch_warnings(
        record=True, action="default", category=ApplicationWarning
    ) as seen:
        warn_application()
        yield seen
        warn_application()


def weak_rsa_jwk() -> RSAKey:
    private = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return RSAKey.import_key(pem, {"kid": "weak"})


def test_reading_pem_key_leaves_warning_filters_alone() -> None:
    strong = ECKey.generate_key("P-256").as_pem(private=True)
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    weak = small.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with watched() as seen:
        SigningKey.from_pem(strong, kid="strong")
        with pytest.raises(JWTSetupError, match="2048"):
            SigningKey.from_pem(weak, kid="weak")
    assert [w.category for w in seen] == [ApplicationWarning]


async def test_jwks_weak_key_eddsa_and_unusable_entries_preserve_warning_filters(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    weak = weak_rsa_jwk()
    idp.extra_jwks.extend(
        [
            weak.as_dict(private=False),
            {"kty": "RSA", "kid": "no-modulus", "e": "AQAB"},
            {"kty": "RSA", "kid": "bad-modulus", "n": "%%%", "e": "AQAB"},
            {"kty": "oct", "kid": "secret", "k": "AAAA"},
            {
                "kty": "RSA",
                "kid": "ed",
                "n": "AQAB",
                "e": "AQAB",
                "alg": "EdDSA",
            },
        ]
    )
    async with serve_idp(tmp_path, idp, ProviderClock()) as (
        _url,
        _transport,
        _cache,
        strategy,
    ):
        good = idp.token()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            forged = idp.token(kid="weak", key=weak)
        with watched() as seen:
            claims = await strategy._verified_claims(good)
        assert claims is not None
        assert [w.category for w in seen] == [ApplicationWarning]
        assert await strategy._verified_claims(forged) is None

    ed_idp = LocalIdP()
    ed_idp.keys["k1"] = OKPKey.generate_key("Ed25519", {"kid": "k1"})
    async with serve_idp(
        tmp_path, ed_idp, ProviderClock(), algorithms=("EdDSA",)
    ) as (_url, _transport, _cache, ed_strategy):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ed_token = ed_idp.token(alg="EdDSA")
        assert await ed_strategy._verified_claims(ed_token) is not None
        with watched() as seen:
            claims = await ed_strategy._verified_claims(ed_token)
        assert claims is not None
        assert [w.category for w in seen] == [ApplicationWarning]
