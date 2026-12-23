"""FastAPI OAuth routes against a real local TLS OIDC provider."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from fastapi import FastAPI

from beanie.auth import (
    AccessRefresh,
    Auth,
    Authority,
    Identifier,
    Identifiers,
    Issued,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RightsSettings,
    Role,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.csrf import csrf_token
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.oauth import OIDC
from beanie.exceptions import OAuthSetupError
from beanie.fastapi import add_beanie_error_handlers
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


class FastApiOAuthMember(User):
    pass


class FastApiOAuthIdentifier(Identifier):
    pass


class FastApiOAuthToken(Token):
    pass


class FastApiOAuthSocial(SocialAccount):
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


def policies() -> dict[str, Any]:
    return {
        "web": Session(),
        "mobile": AccessRefresh(access_ttl=timedelta(minutes=15)),
    }


def build_auth(
    provider: OIDC,
    clock: MovableClock,
    *,
    link_policy: LinkPolicy | None = None,
    rights: RightsSettings | None = None,
    tokens: TokenSettings | None = None,
) -> Auth[FastApiOAuthMember]:
    social_kwargs: dict[str, Any] = {
        "social_model": FastApiOAuthSocial,
        "authenticators": [provider],
        "link_policy": link_policy
        if link_policy is not None
        else LinkPolicy(create=True, link_by_email=True),
    }
    kwargs: dict[str, Any] = {
        "user_model": FastApiOAuthMember,
        "identifier_model": FastApiOAuthIdentifier,
        "token_model": FastApiOAuthToken,
        "hasher": PasswordHasher(scrypt_n=2**12),
        "identifiers": [Identifiers.email()],
        "clock": clock,
        "secrets": Secrets(current=SECRET),
        "tokens": tokens or TokenSettings(policies=policies()),
        "social": SocialSettings(**social_kwargs),
    }
    if rights is not None:
        kwargs["rights"] = rights
    kwargs.setdefault("mfa", MFARealm.disabled())
    return Auth(**kwargs)


def make_app(auth: Auth[FastApiOAuthMember], **router: Any) -> FastAPI:
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(), prefix="/auth")
    app.include_router(fa.oauth_router(base_url=BASE_URL, **router))
    return app


def client_for(app: FastAPI) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=BASE_URL,
        follow_redirects=False,
    )


async def start_flow(
    client: httpx2.AsyncClient,
    idp: LocalOIDC,
    path: str = "/oauth/fake/login",
    **claims: Any,
) -> dict[str, str]:
    if path.endswith("/link"):
        csrf = client.cookies.get("beanie_csrf") or ""
        response = await client.post(path, headers={"X-CSRF-Token": csrf})
        assert response.status_code == 200, response.text
        location = response.json()["url"]
    else:
        response = await client.get(path)
        assert response.status_code == 303, response.text
        location = response.headers["location"]
    query = parse_qs(urlparse(location).query)
    code = idp.authorize(
        redirect_uri=CALLBACK,
        nonce=query["nonce"][0],
        code_challenge=query["code_challenge"][0],
        **claims,
    )
    return {"code": code, "state": query["state"][0]}


async def sign_in(
    client: httpx2.AsyncClient, idp: LocalOIDC, **claims: Any
) -> httpx2.Response:
    query = await start_flow(client, idp, **claims)
    response = await client.get("/oauth/fake/callback", params=query)
    assert response.status_code == 303
    return response


# -- redirect ----------------------------------------------------------------


async def test_login_redirects_to_provider_with_locked_cookie(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            response = await client.get("/oauth/fake/login")
        assert response.status_code == 303
        location = urlparse(response.headers["location"])
        assert f"{location.scheme}://{location.netloc}{location.path}" == (
            "https://idp.example.test/authorize"
        )
        assert parse_qs(location.query)["redirect_uri"] == [CALLBACK]
        assert response.headers["cache-control"] == "no-store"
        cookie = response.headers["set-cookie"].lower()
        for part in (
            "beanie_oauth=",
            "httponly",
            "secure",
            "samesite=lax",
            "max-age=600",
            "path=/oauth",
        ):
            assert part in cookie


async def test_unknown_provider_and_disallowed_policies_are_refused(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            assert (await client.get("/oauth/nope/login")).status_code == 404
            assert (
                await client.get("/oauth/nope/callback")
            ).status_code == 404
            assert (
                await client.get(
                    "/oauth/fake/login", params={"policy": "mobile"}
                )
            ).status_code == 400
            assert (
                await client.get("/oauth/fake/login", params={"policy": "x"})
            ).status_code == 400


# -- web callback ------------------------------------------------------------


async def test_web_callback_sets_session_deletes_flow_cookie_and_redirects(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            query = await start_flow(
                client, idp, "/oauth/fake/login?next=/orders"
            )
            response = await client.get("/oauth/fake/callback", params=query)
            assert response.status_code == 303
            assert response.headers["location"] == "/orders"
            cookies = response.headers.get_list("set-cookie")
            names = [c.split("=")[0] for c in cookies]
            assert {"beanie_session", "beanie_csrf", "beanie_oauth"} <= set(
                names
            )
            deleted = [c for c in cookies if c.startswith("beanie_oauth=")]
            assert "max-age=0" in deleted[0].lower()
            me = await client.get("/auth/me")
            assert me.status_code == 200
            assert me.json()["is_active"] is True


async def test_next_defaults_to_root_and_ignores_external_target(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            query = await start_flow(client, idp)
            default_reply = await client.get(
                "/oauth/fake/callback", params=query
            )
            client.cookies.clear()
            evil_query = await start_flow(
                client, idp, "/oauth/fake/login?next=//evil.example"
            )
            evil_reply = await client.get(
                "/oauth/fake/callback", params=evil_query
            )
        assert default_reply.headers["location"] == "/"
        assert evil_reply.headers["location"] == "/"


@pytest.mark.parametrize(
    "query,code",
    [
        ({"error": "access_denied"}, "cancelled"),
        ({"error": "server_error"}, "provider_error"),
    ],
)
async def test_provider_errors_redirect_to_error_page(
    provider: OIDC,
    idp: LocalOIDC,
    clock: MovableClock,
    query: dict[str, str],
    code: str,
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            ok = await start_flow(client, idp)
            response = await client.get(
                "/oauth/fake/callback",
                params={
                    **query,
                    "error_description": "secret detail <script>",
                    "state": ok["state"],
                },
            )
        assert response.status_code == 303
        assert response.headers["location"] == f"/?error={code}"
        assert "secret" not in response.headers["location"]
        assert "script" not in response.headers["location"]
        assert "beanie_session" not in response.headers.get("set-cookie", "")
        assert response.headers["cache-control"] == "no-store"


async def test_missing_cookie_and_wrong_state_redirect_as_session_expired(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            query = await start_flow(client, idp)
            wrong_state = await client.get(
                "/oauth/fake/callback", params={**query, "state": "forged"}
            )
            client.cookies.clear()
            no_cookie = await client.get("/oauth/fake/callback", params=query)
        assert wrong_state.headers["location"] == "/?error=session_expired"
        assert no_cookie.headers["location"] == "/?error=session_expired"


async def test_link_policy_refusal_redirects_as_access_denied(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(
            provider, clock, link_policy=LinkPolicy(create=False)
        )
        async with client_for(make_app(auth)) as client:
            query = await start_flow(client, idp)
            response = await client.get("/oauth/fake/callback", params=query)
        assert response.headers["location"] == "/?error=access_denied"


async def test_error_url_preserves_existing_query_parameters(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        app = make_app(auth, error_url="/login?from=social")
        async with client_for(app) as client:
            response = await client.get(
                "/oauth/fake/callback", params={"error": "x", "state": "s"}
            )
        assert response.headers["location"] == (
            "/login?from=social&error=session_expired"
        )


async def test_custom_prefix_moves_routes_and_callback_url(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        app = make_app(auth, prefix="/auth/social")
        async with client_for(app) as client:
            response = await client.get("/auth/social/fake/login")
            assert response.status_code == 303
            location = parse_qs(urlparse(response.headers["location"]).query)
            assert location["redirect_uri"] == [
                f"{BASE_URL}/auth/social/fake/callback"
            ]
            assert (await client.get("/oauth/fake/login")).status_code == 404


# -- token policy JSON answers -----------------------------------------------


async def test_token_policy_returns_json_tokens(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        app = make_app(auth, policies=("web", "mobile"))
        async with client_for(app) as client:
            query = await start_flow(
                client, idp, "/oauth/fake/login?policy=mobile&next=/x"
            )
            response = await client.get("/oauth/fake/callback", params=query)
        assert response.status_code == 200
        body = response.json()
        assert body["token_type"] == "bearer"
        assert body["access_token"].startswith("bnt_")
        assert body["refresh_token"].startswith("bnr_")
        assert body["expires_in"] == 900
        assert "beanie_session" not in response.headers.get("set-cookie", "")


@pytest.mark.parametrize(
    "query,code,status",
    [
        ({"error": "access_denied"}, "cancelled", 400),
        ({"error": "server_error"}, "provider_error", 502),
    ],
)
async def test_token_policy_returns_json_errors(
    provider: OIDC,
    idp: LocalOIDC,
    clock: MovableClock,
    query: dict[str, str],
    code: str,
    status: int,
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        app = make_app(auth, policies=("web", "mobile"))
        async with client_for(app) as client:
            ok = await start_flow(
                client, idp, "/oauth/fake/login?policy=mobile"
            )
            response = await client.get(
                "/oauth/fake/callback", params={**query, "state": ok["state"]}
            )
        assert response.status_code == status
        assert response.json() == {"error": code}


async def test_access_denied_has_uniform_403_for_unverified_and_refused_policy(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(
            provider, clock, link_policy=LinkPolicy(create=False)
        )
        await auth.register(
            identifiers={"email": "ann@example.com"},
            password="a long password",
        )
        app = make_app(auth, policies=("web", "mobile"))
        async with client_for(app) as client:
            query = await start_flow(
                client, idp, "/oauth/fake/login?policy=mobile"
            )
            first = await client.get("/oauth/fake/callback", params=query)
            query = await start_flow(
                client,
                idp,
                "/oauth/fake/login?policy=mobile",
                email="nobody@example.com",
            )
            second = await client.get("/oauth/fake/callback", params=query)
        assert first.status_code == second.status_code == 403
        assert first.json() == second.json() == {"error": "access_denied"}


# -- link and unlink ---------------------------------------------------------


async def test_link_and_unlink_require_authentication(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            assert (await client.post("/oauth/fake/link")).status_code == 401
            assert (await client.post("/oauth/fake/unlink")).status_code == 401


async def test_signed_in_user_links_second_provider_account(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            await sign_in(client, idp, sub="u-1")
            query = await start_flow(
                client, idp, "/oauth/fake/link", sub="u-2"
            )
            response = await client.get("/oauth/fake/callback", params=query)
            assert response.status_code == 303
            user = await FastApiOAuthMember.find_one()
            assert user is not None
            accounts = await auth.social_accounts(user)
            assert sorted(a.subject for a in accounts) == ["u-1", "u-2"]


async def test_browser_link_conflict_redirects_to_error_page(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth, error_url="/sign-in")) as bob:
            await sign_in(bob, idp, sub="u-1", email="bob@example.com")
        async with client_for(make_app(auth, error_url="/sign-in")) as ann:
            await sign_in(ann, idp, sub="u-2", email="ann@example.com")
            query = await start_flow(ann, idp, "/oauth/fake/link", sub="u-1")
            response = await ann.get("/oauth/fake/callback", params=query)
        assert response.status_code == 303
        assert response.headers["location"] == "/sign-in?error=access_denied"
        assert "no-store" in response.headers.get("cache-control", "")


async def test_api_bearer_link_conflict_returns_409_json(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(
            provider,
            clock,
            rights=RightsSettings(
                roles=[Role(name="owner", rights={Authority.LINK_ACCOUNTS})]
            ),
        )
        async with client_for(make_app(auth, error_url="/sign-in")) as bob:
            await sign_in(bob, idp, sub="u-1", email="bob@example.com")
        async with client_for(make_app(auth, error_url="/sign-in")) as ann:
            await sign_in(ann, idp, sub="u-2", email="ann@example.com")
        ann_user = await auth.find_user("email", "ann@example.com")
        assert ann_user is not None
        await ann_user.set({"roles": ["owner"]})
        issued = await auth.login(ann_user, policy="mobile")
        assert isinstance(issued, Issued)
        headers = {"authorization": f"Bearer {issued.token}"}
        async with client_for(make_app(auth, error_url="/sign-in")) as api:
            begun = await api.post("/oauth/fake/link", headers=headers)
            assert begun.status_code == 200, begun.text
            url = urlparse(begun.json()["url"])
            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            code = idp.authorize(
                sub="u-1",
                redirect_uri=params["redirect_uri"],
                nonce=params["nonce"],
                code_challenge=params["code_challenge"],
            )
            response = await api.get(
                "/oauth/fake/callback",
                params={"code": code, "state": params["state"]},
                headers=headers,
            )
        assert response.status_code == 409
        assert response.json() == {"error": "access_denied"}


async def test_unlink_requires_csrf_and_removes_provider_when_another_exists(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            await sign_in(client, idp)
            user = await FastApiOAuthMember.find_one()
            assert user is not None
            await auth.link_account(
                user, ProviderIdentity(provider="github", subject="gh-1")
            )
            no_csrf = await client.post("/oauth/fake/unlink")
            assert no_csrf.status_code == 403
            assert no_csrf.json()["detail"]["code"] == "csrf"
            csrf = client.cookies.get("beanie_csrf") or ""
            response = await client.post(
                "/oauth/fake/unlink", headers={"X-CSRF-Token": csrf}
            )
            assert response.status_code == 204
            accounts = await auth.social_accounts(user)
            assert [a.provider for a in accounts] == ["github"]


async def test_unlinking_last_sign_in_method_returns_409(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            await sign_in(client, idp)
            csrf = client.cookies.get("beanie_csrf") or ""
            response = await client.post(
                "/oauth/fake/unlink", headers={"X-CSRF-Token": csrf}
            )
            assert response.status_code == 409
            assert response.json()["detail"]["message"] == (
                "this is the only way to sign in"
            )
            assert response.json()["detail"]["code"] == "last_sign_in_method"
            assert (await client.get("/auth/me")).status_code == 200


async def test_unlinking_account_not_linked_returns_404(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        other_user = await auth.register(
            identifiers={"email": "bob@example.com"},
            password="a long password",
        )
        token = await auth.login(other_user, policy="web")
        assert isinstance(token, Issued)
        async with client_for(make_app(auth)) as client:
            client.cookies.set("beanie_session", token.token)
            response = await client.post(
                "/oauth/fake/unlink",
                json={"password": "a long password"},
                headers={"X-CSRF-Token": csrf_token(token.token)},
            )
        assert response.status_code == 404


def test_router_setup_refuses_empty_base_url_and_unknown_policy(
    provider: OIDC, clock: MovableClock
) -> None:
    auth = build_auth(provider, clock)
    with pytest.raises(OAuthSetupError, match="base_url"):
        FastAPIAuth(auth).oauth_router(base_url="")
    with pytest.raises(OAuthSetupError, match="policy"):
        FastAPIAuth(auth).oauth_router(base_url=BASE_URL, policies=("nope",))


async def test_api_token_cannot_link_or_unlink_without_account_link_right(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            await sign_in(client, idp)
        user = await FastApiOAuthMember.find_one()
        assert user is not None
        await auth.link_account(
            user, ProviderIdentity(provider="github", subject="gh-1")
        )
        issued = await auth.login(user, policy="mobile")
        assert isinstance(issued, Issued)
        headers = {"authorization": f"Bearer {issued.token}"}
        async with client_for(make_app(auth)) as client:
            link_reply = await client.post("/oauth/fake/link", headers=headers)
            assert link_reply.status_code == 403
            assert link_reply.json()["detail"]["code"] == "not_allowed"
            unlink_reply = await client.post(
                "/oauth/fake/unlink", headers=headers
            )
            assert unlink_reply.status_code == 403
            assert unlink_reply.json()["detail"]["code"] == "not_allowed"
        accounts = await auth.social_accounts(user)
        assert sorted(a.provider for a in accounts) == ["fake", "github"]


async def test_link_route_succeeds_without_web_policy(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    password = "a long enough password"
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(
            provider,
            clock,
            tokens=TokenSettings(
                policies={
                    "mobile": AccessRefresh(access_ttl=timedelta(minutes=15)),
                }
            ),
            rights=RightsSettings(
                roles=[Role(name="owner", rights={Authority.LINK_ACCOUNTS})]
            ),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=password,
            roles=["owner"],
        )
        issued = await auth.login(user, policy="mobile")
        assert isinstance(issued, Issued)
        headers = {"authorization": f"Bearer {issued.token}"}
        async with client_for(make_app(auth, policies=("mobile",))) as client:
            begun = await client.post(
                "/oauth/fake/link",
                json={"password": password},
                headers=headers,
            )
            assert begun.status_code == 200, begun.text
            url = urlparse(begun.json()["url"])
            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            code = idp.authorize(
                sub="u-mobile-link",
                redirect_uri=params["redirect_uri"],
                nonce=params["nonce"],
                code_challenge=params["code_challenge"],
            )
            callback = await client.get(
                "/oauth/fake/callback",
                params={"code": code, "state": params["state"]},
                headers=headers,
            )
            assert callback.status_code == 303, callback.text
        accounts = await auth.social_accounts(user)
        assert [a.subject for a in accounts] == ["u-mobile-link"]


async def test_custom_session_policy_links_and_redirects_on_conflict_without_web_policy(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    password = "a long enough password"
    async with init(
        FastApiOAuthMember,
        FastApiOAuthIdentifier,
        FastApiOAuthToken,
        FastApiOAuthSocial,
    ):
        auth = build_auth(
            provider,
            clock,
            tokens=TokenSettings(policies={"portal": Session()}),
        )
        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=password
        )
        await auth.link_account(
            bob, ProviderIdentity(provider="fake", subject="u-bob")
        )
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=password
        )
        issued = await auth.login(ann, policy="portal")
        assert isinstance(issued, Issued)
        csrf = csrf_token(issued.token)
        app = make_app(auth, error_url="/sign-in", policies=("portal",))
        async with client_for(app) as client:
            client.cookies.set("beanie_session", issued.token)
            client.cookies.set("beanie_csrf", csrf)
            begun = await client.post(
                "/oauth/fake/link",
                json={"password": password},
                headers={"X-CSRF-Token": csrf},
            )
            assert begun.status_code == 200, begun.text
            url = urlparse(begun.json()["url"])
            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            code = idp.authorize(
                sub="u-bob",
                redirect_uri=params["redirect_uri"],
                nonce=params["nonce"],
                code_challenge=params["code_challenge"],
            )
            conflict = await client.get(
                "/oauth/fake/callback",
                params={"code": code, "state": params["state"]},
            )
            assert conflict.status_code == 303
            assert (
                conflict.headers["location"] == "/sign-in?error=access_denied"
            )

            # Provider error (OAuthError) during custom-session linking also redirects.
            begun_cancel = await client.post(
                "/oauth/fake/link",
                json={"password": password},
                headers={"X-CSRF-Token": csrf},
            )
            assert begun_cancel.status_code == 200, begun_cancel.text
            cancel_url = urlparse(begun_cancel.json()["url"])
            cancel_params = {
                k: v[0] for k, v in parse_qs(cancel_url.query).items()
            }
            cancelled = await client.get(
                "/oauth/fake/callback",
                params={
                    "error": "access_denied",
                    "state": cancel_params["state"],
                },
            )
        assert cancelled.status_code == 303
        assert cancelled.headers["location"] == "/sign-in?error=cancelled"
