"""Framework-free OAuthService: setup, signed state cookie, callbacks, link mode, and return-path limits."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from beanie.auth import (
    AccessRefresh,
    Auth,
    Identifier,
    Identifiers,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.oauth import OIDC, Begun, GitHub, OAuthService
from beanie.exceptions import (
    AuthRefusedError,
    AuthSetupError,
    IdentityConflictError,
    LastSignInMethodError,
    OAuthError,
    OAuthSetupError,
    UnknownProviderError,
)
from tests.support.auth_providers import TLS_HOST, MovableClock
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    serve_oidc,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40
DEFAULT_SECRETS = Secrets(current=SECRET)
PASSWORD = "a long enough password"
LONG_RETURN_PATH = "/search?q=" + "q" * 1700


class ServiceMember(User):
    pass


class ServiceIdentifier(Identifier):
    pass


class ServiceToken(Token):
    pass


class ServiceSocial(SocialAccount):
    pass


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
def transport(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LoopbackRoutingTransport:
    return oidc_server[1]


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


def build_auth(
    providers: list[Any],
    clock: MovableClock,
    *,
    secrets: Secrets | None = DEFAULT_SECRETS,
    tokens: TokenSettings | None = None,
    link_policy: LinkPolicy | None = None,
) -> Auth[ServiceMember]:
    social_kwargs: dict[str, Any] = {
        "social_model": ServiceSocial,
        "authenticators": providers,
        "link_policy": link_policy
        if link_policy is not None
        else LinkPolicy(create=True, link_by_email=True),
    }
    return Auth(
        user_model=ServiceMember,
        identifier_model=ServiceIdentifier,
        token_model=ServiceToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        secrets=secrets,
        tokens=tokens or TokenSettings(policies={"web": Session()}),
        social=SocialSettings(**social_kwargs),
        mfa=MFARealm.disabled(),
    )


def make_service(auth: Auth[ServiceMember], **extra: Any) -> OAuthService:
    return OAuthService(auth, base_url=BASE_URL, **extra)


async def round_trip(
    svc: OAuthService, idp: LocalOIDC, **claims: Any
) -> tuple[Begun, dict[str, str]]:
    """Run begin -> provider authorize and return (begun, callback_query)."""
    next_url = claims.pop("next_url", None)
    begun = await svc.begin("fake", next_url=next_url)
    query = parse_qs(urlparse(begun.url).query)
    code = idp.authorize(
        redirect_uri=CALLBACK,
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        **claims,
    )
    return begun, {"code": code, "state": query["state"][0]}


async def register_member(
    auth: Auth[ServiceMember], email: str = "ann@example.com"
) -> ServiceMember:
    return await auth.register(identifiers={"email": email}, password=PASSWORD)


# -- setup -------------------------------------------------------------------


def test_base_url_is_required(provider: OIDC, clock: MovableClock) -> None:
    auth = build_auth([provider], clock)
    with pytest.raises(OAuthSetupError, match="base_url"):
        OAuthService(auth, base_url="")


@pytest.mark.parametrize(
    "bad",
    [
        "http://app.example.test",
        "https://app.example.test?x=1",
        "https://app.example.test#frag",
        "app.example.test",
        "ftp://app.example.test",
        "http://localhost.example.test",
        "http://10.0.0.5",
    ],
)
def test_bad_base_url_is_refused(
    provider: OIDC, clock: MovableClock, bad: str
) -> None:
    auth = build_auth([provider], clock)
    with pytest.raises(OAuthSetupError, match="base_url"):
        OAuthService(auth, base_url=bad)


@pytest.mark.parametrize(
    "host",
    [
        TLS_HOST,
        LOCALHOST,
        "127.0.0.2",
        "[::1]",
        f"[::ffff:{LOCALHOST}]",
    ],
)
def test_plain_http_is_allowed_for_localhost(
    provider: OIDC, clock: MovableClock, host: str
) -> None:
    good = f"http://{host}:{closed_port()}"
    svc = OAuthService(build_auth([provider], clock), base_url=good)
    assert svc.callback_url("fake") == f"{good}/oauth/fake/callback"


def test_trailing_slash_and_custom_prefix(
    provider: OIDC, clock: MovableClock
) -> None:
    svc = OAuthService(
        build_auth([provider], clock),
        base_url="https://app.example.test/",
        prefix="/auth/social",
    )
    assert svc.callback_url("fake") == (
        "https://app.example.test/auth/social/fake/callback"
    )


@pytest.mark.parametrize("bad_prefix", ["oauth", "/oauth/"])
def test_prefix_must_be_a_path(
    provider: OIDC, clock: MovableClock, bad_prefix: str
) -> None:
    with pytest.raises(OAuthSetupError, match="prefix"):
        OAuthService(
            build_auth([provider], clock), base_url=BASE_URL, prefix=bad_prefix
        )


def test_root_prefix_builds_callback_without_double_slash(
    provider: OIDC, clock: MovableClock
) -> None:
    svc = OAuthService(
        build_auth([provider], clock), base_url=BASE_URL, prefix="/"
    )
    assert svc.callback_url("fake") == f"{BASE_URL}/fake/callback"


def test_secret_is_required(provider: OIDC, clock: MovableClock) -> None:
    auth = build_auth([provider], clock, secrets=None)
    with pytest.raises(OAuthSetupError, match="secret"):
        OAuthService(auth, base_url=BASE_URL)


def test_only_redirect_oauth_providers_are_offered(
    provider: OIDC, clock: MovableClock
) -> None:
    class NonRedirectProvider:
        name = "plain"

        async def identify(self, proof: Any) -> None:
            return None

    auth = build_auth([provider, NonRedirectProvider()], clock)
    svc = make_service(auth)
    assert svc.names == ["fake"]
    with pytest.raises(UnknownProviderError) as caught:
        svc.provider("plain")
    assert caught.value.beanie_code == "unknown_provider"
    assert "'plain'" in str(caught.value)
    assert caught.value.beanie_hint


def test_unknown_provider_raises_unknown_provider_error(
    provider: OIDC, clock: MovableClock
) -> None:
    with pytest.raises(UnknownProviderError) as caught:
        make_service(build_auth([provider], clock)).provider("nope")
    assert caught.value.beanie_code == "unknown_provider"
    assert "'nope'" in str(caught.value)
    assert caught.value.beanie_hint


# -- begin -------------------------------------------------------------------


async def test_begin_gives_redirect_and_signed_cookie(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun = await svc.begin("fake")
        query = parse_qs(urlparse(begun.url).query)
        assert query["redirect_uri"] == [CALLBACK]
        assert begun.max_age == 600
        assert begun.cookie


async def test_begin_refuses_return_path_that_cannot_fit(
    clock: MovableClock,
) -> None:
    github = GitHub(
        client_id="local-client", client_secret="local-placeholder"
    )
    auth = build_auth([github], clock)
    svc = make_service(auth)
    with pytest.raises(AuthRefusedError, match="return path") as rejected:
        await svc.begin("github", next_url=LONG_RETURN_PATH)
    assert not isinstance(rejected.value, AuthSetupError)
    assert rejected.value.status == 400
    assert "shorten" in (rejected.value.beanie_hint or "").lower()


async def test_begin_round_trips_local_return_path_in_state(
    clock: MovableClock,
) -> None:
    github = GitHub(
        client_id="local-client", client_secret="local-placeholder"
    )
    auth = build_auth([github], clock)
    svc = make_service(auth)
    begun = await svc.begin("github", next_url="/search?q=orders")
    stored = auth.read_state(begun.cookie, "oauth")
    assert stored is not None
    assert stored[1]["x"] == "/search?q=orders"


@pytest.mark.parametrize(
    "given,kept",
    [
        ("/orders?x=1", "/orders?x=1"),
        (None, "/"),
        ("", "/"),
        ("orders", "/"),
        ("//evil.example", "/"),
        ("/a\b", "/"),
        ("/a\nb", "/"),
        ("/" + "a" * 3000, "/"),
        ("https://evil.example", "/"),
    ],
)
async def test_begin_keeps_next_url_only_when_it_is_a_safe_local_path(
    clock: MovableClock, given: str | None, kept: str
) -> None:
    github = GitHub(
        client_id="local-client", client_secret="local-placeholder"
    )
    auth = build_auth([github], clock)
    svc = make_service(auth)
    begun = await svc.begin("github", next_url=given)
    stored = auth.read_state(begun.cookie, "oauth")
    assert stored is not None
    assert stored[1]["x"] == kept


# -- callback ----------------------------------------------------------------


async def test_new_user_gets_account_and_session(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        done = await svc.finish("fake", query, begun.cookie)
        assert done.issued is not None
        assert done.issued.token.startswith("bns_")
        assert done.linked is False
        assert done.next_url == "/"
        assert await ServiceMember.count() == 1
        stored = await ServiceMember.find_one()
        assert stored is not None
        assert done.user.id == stored.id


async def test_returning_user_logs_into_same_account(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        first = await svc.finish("fake", query, begun.cookie)
        begun, query = await round_trip(svc, idp)
        second = await svc.finish("fake", query, begun.cookie)
        assert first.user.id == second.user.id
        assert await ServiceMember.count() == 1


async def test_next_url_comes_back_through_cookie(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp, next_url="/orders?page=2")
        done = await svc.finish("fake", query, begun.cookie)
        assert done.next_url == "/orders?page=2"


@pytest.mark.parametrize(
    "bad",
    [
        "//evil.example.test",
        "https://evil.example.test/x",
        "/\\evil.example.test",
        "javascript:alert(1)",
        "orders",
        "/ok\r\nSet-Cookie: x=1",
        "/" + "a" * 3000,
        "",
    ],
)
async def test_next_url_only_allows_local_paths_on_finish(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock, bad: str
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp, next_url=bad)
        assert (await svc.finish("fake", query, begun.cookie)).next_url == "/"


async def test_missing_or_corrupt_cookie_is_session_expired(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        _, query = await round_trip(svc, idp)
        for cookie in (None, "", "garbage"):
            with pytest.raises(OAuthError) as caught:
                await svc.finish("fake", query, cookie)
            assert caught.value.beanie_code == "session_expired"
            assert "no valid cookie" in str(caught.value)


async def test_incomplete_cookie_payload_is_session_expired(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth([provider], clock)
        svc = make_service(auth)
        cookie = auth.issue_state(
            "oauth",
            "fake",
            ttl=timedelta(minutes=5),
            data={"s": "state-only"},
        )
        with pytest.raises(OAuthError) as caught:
            await svc.finish(
                "fake", {"code": "c", "state": "state-only"}, cookie
            )
        assert caught.value.beanie_code == "session_expired"
        assert "incomplete" in str(caught.value)


async def test_wrong_or_missing_state_is_session_expired(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        for state in ("other", ""):
            with pytest.raises(OAuthError) as caught:
                await svc.finish(
                    "fake", {**query, "state": state}, begun.cookie
                )
            assert caught.value.beanie_code == "session_expired"
            assert "state does not match" in str(caught.value)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", {"code": query["code"]}, begun.cookie)
        assert caught.value.beanie_code == "session_expired"
        assert "state does not match" in str(caught.value)


async def test_cookie_expires_after_ten_minutes(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        clock.advance(minutes=11)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "session_expired"
        assert "no valid cookie" in str(caught.value)


async def test_cookie_of_another_provider_is_refused(
    provider: OIDC,
    transport: LoopbackRoutingTransport,
    clock: MovableClock,
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        other = OIDC(
            "other",
            discovery_url=provider.discovery_url,
            client_id="x",
            client_secret="y",
            transport=transport,
        )
        svc = make_service(build_auth([provider, other], clock))
        begun = await svc.begin("other")
        query = parse_qs(urlparse(begun.url).query)
        with pytest.raises(OAuthError) as caught:
            await svc.finish(
                "fake", {"code": "c", "state": query["state"][0]}, begun.cookie
            )
        assert caught.value.beanie_code == "session_expired"
        assert "no valid cookie" in str(caught.value)


async def test_cookie_signed_with_another_secret_is_refused(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        other = make_service(
            build_auth([provider], clock, secrets=Secrets(current="z" * 40))
        )
        with pytest.raises(OAuthError) as caught:
            await other.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "session_expired"
        assert "no valid cookie" in str(caught.value)


async def test_provider_access_denied_maps_to_cancelled(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        failed = {"error": "access_denied", "state": query["state"]}
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", failed, begun.cookie)
        assert caught.value.beanie_code == "cancelled"
        assert "'access_denied'" in str(caught.value)


@pytest.mark.parametrize(
    "error", ["server_error", "temporarily_unavailable", "invalid_scope", "x"]
)
async def test_other_provider_errors_map_to_provider_error(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock, error: str
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        failed = {
            "error": error,
            "error_description": "secret detail",
            "state": query["state"],
        }
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", failed, begun.cookie)
        assert caught.value.beanie_code == "provider_error"
        assert repr(error) in str(caught.value)
        assert "secret detail" not in str(caught.value)
        assert "secret detail" not in caught.value.public_text


async def test_provider_error_details_are_quoted_in_log_and_message(
    provider: OIDC,
    idp: LocalOIDC,
    clock: MovableClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        description = "Service temporarily unavailable"
        failed = {
            "error": "temporarily_unavailable",
            "error_description": description,
            "state": query["state"],
        }
        with (
            caplog.at_level("INFO", logger="beanie.auth.oauth"),
            pytest.raises(OAuthError) as caught,
        ):
            await svc.finish("fake", failed, begun.cookie)
        assert caught.value.beanie_code == "provider_error"
        assert repr(description) in caplog.text
        assert repr(failed["error"]) in caplog.text
        assert repr(failed["error"]) in caught.value.message


async def test_error_callback_still_requires_matching_state(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, _ = await round_trip(svc, idp)
        with pytest.raises(OAuthError) as caught:
            await svc.finish(
                "fake",
                {"error": "access_denied", "state": "forged"},
                begun.cookie,
            )
        assert caught.value.beanie_code == "session_expired"
        assert "state does not match" in str(caught.value)


async def test_callback_without_code_is_provider_error(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", {"state": query["state"]}, begun.cookie)
        assert caught.value.beanie_code == "provider_error"
        assert "no code" in str(caught.value)


async def test_bad_code_is_provider_error(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", {**query, "code": "forged"}, begun.cookie)
        assert caught.value.beanie_code == "provider_error"
        assert "invalid_grant" in str(caught.value)


async def test_replay_of_used_code_fails(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        await svc.finish("fake", query, begun.cookie)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "provider_error"
        assert "invalid_grant" in str(caught.value)


async def test_provider_identify_returning_none_is_access_denied(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    class NobodyOIDC:
        def __init__(self, inner: OIDC) -> None:
            self._inner = inner
            self.name = inner.name
            self.redirect = True
            self.logout = False

        async def start(self, redirect_uri: str) -> Any:
            return await self._inner.start(redirect_uri)

        async def identify(self, proof: Any) -> None:
            return None

    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([NobodyOIDC(provider)], clock))
        begun, query = await round_trip(svc, idp, sub="u-1")
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert caught.value.beanie_hint
        assert await ServiceMember.count() == 0


async def test_link_policy_refusal_is_access_denied(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(
            build_auth([provider], clock, link_policy=LinkPolicy(create=False))
        )
        begun, query = await round_trip(svc, idp)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "no user may log in with this identity" in str(caught.value)
        assert caught.value.beanie_hint
        assert await ServiceMember.count() == 0


async def test_unverified_local_account_is_access_denied(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth([provider], clock)
        await register_member(auth)
        svc = make_service(auth)
        begun, query = await round_trip(svc, idp)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "ann@example.com" not in str(caught.value)
        assert "ann@example.com" not in caught.value.public_text
        assert "not verified" in caught.value.reason
        assert str(caught.value).startswith("access_denied")


async def test_inactive_user_is_access_denied(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        done = await svc.finish("fake", query, begun.cookie)
        await done.user.set({"is_active": False})
        begun, query = await round_trip(svc, idp)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie)
        assert caught.value.beanie_code == "access_denied"
        assert "no user may log in with this identity" in str(caught.value)
        assert caught.value.beanie_hint


async def test_verified_local_account_links_the_provider_login(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth([provider], clock)
        user = await register_member(auth)
        row = await ServiceIdentifier.find_one({"value": "ann@example.com"})
        assert row is not None
        await row.set({"verified_at": clock.now})
        svc = make_service(auth)
        begun, query = await round_trip(svc, idp)
        done = await svc.finish("fake", query, begun.cookie)
        assert done.user.id == user.id


async def test_link_by_email_can_be_disabled(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth(
            [provider],
            clock,
            link_policy=LinkPolicy(create=True, link_by_email=False),
        )
        local = await register_member(auth)
        row = await ServiceIdentifier.find_one({"value": "ann@example.com"})
        assert row is not None
        await row.set({"verified_at": clock.now})
        svc = make_service(auth)
        begun, query = await round_trip(svc, idp)
        done = await svc.finish("fake", query, begun.cookie)
        assert await ServiceMember.count() == 2
        assert done.user.id != local.id


# -- link mode ---------------------------------------------------------------


async def test_signed_in_user_links_an_account(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth([provider], clock)
        user = await register_member(auth)
        svc = make_service(auth)
        begun = await svc.begin("fake", link_user=user)
        query = parse_qs(urlparse(begun.url).query)
        code = idp.authorize(
            redirect_uri=CALLBACK,
            nonce=query["nonce"][0],
            code_challenge=query["code_challenge"][0],
            sub="u-9",
            email="other@example.com",
        )
        done = await svc.finish(
            "fake",
            {"code": code, "state": query["state"][0]},
            begun.cookie,
            link_user=user,
        )
        assert done.linked is True
        assert done.issued is None
        accounts = await auth.social_accounts(user)
        assert [a.subject for a in accounts] == ["u-9"]


async def test_link_mode_requires_same_user_at_callback(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth([provider], clock)
        ann = await register_member(auth, "ann@example.com")
        bob = await register_member(auth, "bob@example.com")
        svc = make_service(auth)
        begun = await svc.begin("fake", link_user=ann)
        query = parse_qs(urlparse(begun.url).query)
        args = {"code": "c", "state": query["state"][0]}
        for who in (bob, None):
            with pytest.raises(OAuthError) as caught:
                await svc.finish("fake", args, begun.cookie, link_user=who)
            assert caught.value.beanie_code == "session_expired"
            assert "not the one who began" in str(caught.value)


async def test_login_cookie_cannot_be_used_to_link(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth([provider], clock)
        ann = await register_member(auth)
        svc = make_service(auth)
        begun, query = await round_trip(svc, idp)
        with pytest.raises(OAuthError) as caught:
            await svc.finish("fake", query, begun.cookie, link_user=ann)
        assert caught.value.beanie_code == "session_expired"
        assert "cookie is for a login" in str(caught.value)


async def test_linking_account_of_another_user_raises_identity_conflict(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth([provider], clock)
        svc = make_service(auth)
        begun, query = await round_trip(svc, idp, sub="u-1")
        await svc.finish("fake", query, begun.cookie)
        bob = await register_member(auth, "bob@example.com")
        begun = await svc.begin("fake", link_user=bob)
        q = parse_qs(urlparse(begun.url).query)
        code = idp.authorize(
            redirect_uri=CALLBACK,
            nonce=q["nonce"][0],
            code_challenge=q["code_challenge"][0],
            sub="u-1",
        )
        with pytest.raises(IdentityConflictError) as caught:
            await svc.finish(
                "fake",
                {"code": code, "state": q["state"][0]},
                begun.cookie,
                link_user=bob,
            )
        assert caught.value.beanie_code == "identity_conflict"
        assert "already linked" in str(caught.value)


async def test_unlink_removes_linked_account_and_returns_false_when_absent(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth([provider], clock)
        user = await register_member(auth)
        svc = make_service(auth)
        begun = await svc.begin("fake", link_user=user)
        q = parse_qs(urlparse(begun.url).query)
        code = idp.authorize(
            redirect_uri=CALLBACK,
            nonce=q["nonce"][0],
            code_challenge=q["code_challenge"][0],
            sub="u-9",
        )
        await svc.finish(
            "fake",
            {"code": code, "state": q["state"][0]},
            begun.cookie,
            link_user=user,
        )
        assert await svc.unlink("fake", user) is True
        assert await svc.unlink("fake", user) is False


async def test_last_sign_in_method_cannot_be_unlinked(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        begun, query = await round_trip(svc, idp)
        done = await svc.finish("fake", query, begun.cookie)
        with pytest.raises(LastSignInMethodError, match="only way") as caught:
            await svc.unlink("fake", done.user)
        assert caught.value.beanie_code == "last_sign_in_method"


async def test_unlink_unknown_provider_raises_unknown_provider_error(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth([provider], clock)
        user = await register_member(auth)
        with pytest.raises(UnknownProviderError) as caught:
            await make_service(auth).unlink("nope", user)
        assert caught.value.beanie_code == "unknown_provider"
        assert "'nope'" in str(caught.value)
        assert caught.value.beanie_hint


# -- policy in cookie --------------------------------------------------------


async def test_login_policy_travels_in_signed_cookie(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth(
            [provider],
            clock,
            tokens=TokenSettings(
                policies={
                    "web": Session(),
                    "mobile": AccessRefresh(access_ttl=timedelta(minutes=15)),
                }
            ),
        )
        svc = make_service(auth)
        begun = await svc.begin("fake", policy="mobile")
        q = parse_qs(urlparse(begun.url).query)
        code = idp.authorize(
            redirect_uri=CALLBACK,
            nonce=q["nonce"][0],
            code_challenge=q["code_challenge"][0],
        )
        done = await svc.finish(
            "fake", {"code": code, "state": q["state"][0]}, begun.cookie
        )
        assert done.policy == "mobile"
        assert done.issued is not None
        assert done.issued.refresh_token is not None


async def test_unknown_policy_is_refused_at_begin(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        svc = make_service(build_auth([provider], clock))
        with pytest.raises(OAuthSetupError, match="policy"):
            await svc.begin("fake", policy="nope")


async def test_link_mode_begin_and_finish_succeed_without_web_policy(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        ServiceMember, ServiceIdentifier, ServiceToken, ServiceSocial
    ):
        auth = build_auth(
            [provider],
            clock,
            tokens=TokenSettings(
                policies={
                    "mobile": AccessRefresh(access_ttl=timedelta(minutes=15)),
                }
            ),
        )
        user = await register_member(auth)
        svc = make_service(auth)
        begun = await svc.begin("fake", link_user=user)
        query = parse_qs(urlparse(begun.url).query)
        code = idp.authorize(
            redirect_uri=CALLBACK,
            nonce=query["nonce"][0],
            code_challenge=query["code_challenge"][0],
            sub="u-no-web",
            email="other@example.com",
        )
        done = await svc.finish(
            "fake",
            {"code": code, "state": query["state"][0]},
            begun.cookie,
            link_user=user,
        )
        assert done.linked is True
        assert done.issued is None
        accounts = await auth.social_accounts(user)
        assert [a.subject for a in accounts] == ["u-no-web"]

        # Login mode without link_user still requires the configured policy.
        with pytest.raises(OAuthSetupError, match="policy") as caught:
            await svc.begin("fake")
        assert caught.value.beanie_hint
