"""Starlette OAuth routes against a real local TLS OIDC provider."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    AccessRefresh,
    Auth,
    Authority,
    Backend,
    BasicStrategy,
    BasicTransport,
    BearerTransport,
    BrowserSettings,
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
    TokenLimit,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.csrf import csrf_token
from beanie.auth.oauth import OIDC
from beanie.auth.starlette import StarletteBackend, on_error
from beanie.auth.starlette.oauth import oauth_routes
from beanie.exceptions import (
    OAuthSetupError,
    UnauthenticatedError,
    UnknownPolicyError,
    UnknownProviderError,
)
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


class StarletteOAuthMember(User):
    pass


class StarletteOAuthIdentifier(Identifier):
    pass


class StarletteOAuthToken(Token):
    pass


class StarletteOAuthSocial(SocialAccount):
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


def build_auth(
    provider: Any,
    clock: MovableClock,
    *,
    tokens: TokenSettings | None = None,
    rights: RightsSettings | None = None,
) -> Auth[StarletteOAuthMember]:
    kwargs: dict[str, Any] = {
        "user_model": StarletteOAuthMember,
        "identifier_model": StarletteOAuthIdentifier,
        "token_model": StarletteOAuthToken,
        "hasher": PasswordHasher(scrypt_n=2**12),
        "identifiers": [Identifiers.email()],
        "clock": clock,
        "secrets": Secrets(current=SECRET),
        "tokens": tokens
        or TokenSettings(
            policies={
                "web": Session(),
                "mobile": AccessRefresh(access_ttl=timedelta(minutes=15)),
            }
        ),
        "social": SocialSettings(
            social_model=StarletteOAuthSocial,
            authenticators=[provider],
            link_policy=LinkPolicy(create=True, link_by_email=True),
        ),
    }
    if rights is not None:
        kwargs["rights"] = rights
    kwargs.setdefault("mfa", MFARealm.disabled())
    return Auth(**kwargs)


def make_app(
    auth: Auth[StarletteOAuthMember],
    *,
    browser_settings: BrowserSettings | None = None,
    **router: Any,
) -> Starlette:
    def me(request: Request) -> JSONResponse:
        return JSONResponse({"authenticated": request.user.is_authenticated})

    backend = (
        StarletteBackend(auth, browser_settings=browser_settings)
        if browser_settings is not None
        else StarletteBackend(auth)
    )
    route_kwargs: dict[str, Any] = dict(router)
    if browser_settings is not None:
        route_kwargs["browser_settings"] = browser_settings
    app = Starlette(
        routes=[
            *oauth_routes(auth, base_url=BASE_URL, **route_kwargs),
            Route("/me", me),
        ],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=backend,
                on_error=on_error,
            )
        ],
    )
    add_beanie_error_handlers(app)
    return app


def client_for(app: Starlette) -> httpx2.AsyncClient:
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


async def api_headers(
    auth: Auth[StarletteOAuthMember], user: StarletteOAuthMember, **kwargs: Any
) -> dict[str, str]:
    issued = await auth.login(user, policy="mobile", **kwargs)
    assert isinstance(issued, Issued)
    return {"authorization": f"Bearer {issued.token}"}


async def test_login_redirects_and_sets_locked_cookie(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            response = await client.get("/oauth/fake/login")
        assert response.status_code == 303
        assert response.headers["location"].startswith(
            "https://idp.example.test/authorize"
        )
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


async def test_login_sets_session_and_redirects_to_next(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            query = await start_flow(
                client, idp, "/oauth/fake/login?next=/orders"
            )
            response = await client.get("/oauth/fake/callback", params=query)
            assert response.status_code == 303
            assert response.headers["location"] == "/orders"
            names = [
                c.split("=")[0]
                for c in response.headers.get_list("set-cookie")
            ]
            assert {"beanie_session", "beanie_csrf", "beanie_oauth"} <= set(
                names
            )
            me = await client.get("/me")
            assert me.json() == {"authenticated": True}


async def test_routes_and_middleware_share_browser_settings(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        settings = BrowserSettings(
            csrf_cookie_name="app_csrf",
            csrf_header_name="x-app-csrf",
            cookie_samesite="strict",
        )
        app = make_app(auth, browser_settings=settings)

        def update(request: Request) -> JSONResponse:
            return JSONResponse(
                {"authenticated": request.user.is_authenticated}
            )

        app.add_route("/update", update, methods=["POST"])
        async with client_for(app) as client:
            response = await sign_in(client, idp)
            issued: SimpleCookie = SimpleCookie()
            for header in response.headers.get_list("set-cookie"):
                issued.load(header)
            for name in ("beanie_session", "app_csrf"):
                assert issued[name]["path"] == "/"
                assert issued[name]["domain"] == ""
                assert issued[name]["samesite"].lower() == "strict"
            csrf = client.cookies.get("app_csrf")
            assert csrf
            no_csrf = await client.post("/update")
            assert no_csrf.status_code == 403
            assert no_csrf.json()["detail"]["code"] == "csrf"
            wrong_header = await client.post(
                "/update", headers={"x-csrf-token": csrf}
            )
            assert wrong_header.status_code == 403
            assert wrong_header.json()["detail"]["code"] == "csrf"
            saved = await client.post("/update", headers={"x-app-csrf": csrf})
            assert saved.status_code == 200
            assert saved.json() == {"authenticated": True}


async def test_external_next_is_ignored_and_errors_redirect_to_error_url(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth, error_url="/login")) as client:
            evil_query = await start_flow(
                client, idp, "/oauth/fake/login?next=//evil.example"
            )
            evil_reply = await client.get(
                "/oauth/fake/callback", params=evil_query
            )
            client.cookies.clear()
            ok = await start_flow(client, idp)
            cancelled = await client.get(
                "/oauth/fake/callback",
                params={"error": "access_denied", "state": ok["state"]},
            )
            ok_forged = await start_flow(client, idp)
            forged = await client.get(
                "/oauth/fake/callback", params={**ok_forged, "state": "forged"}
            )
        assert evil_reply.headers["location"] == "/"
        assert cancelled.headers["location"] == "/login?error=cancelled"
        assert forged.headers["location"] == "/login?error=session_expired"
        assert "beanie_session" not in cancelled.headers.get("set-cookie", "")


async def test_token_policy_answers_with_json_and_json_errors(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        app = make_app(auth, policies=("web", "mobile"))
        async with client_for(app) as client:
            query = await start_flow(
                client, idp, "/oauth/fake/login?policy=mobile"
            )
            response = await client.get("/oauth/fake/callback", params=query)
            assert response.status_code == 200
            assert response.json()["refresh_token"].startswith("bnr_")
            assert response.json()["expires_in"] == 900
            ok = await start_flow(
                client, idp, "/oauth/fake/login?policy=mobile"
            )
            failed = await client.get(
                "/oauth/fake/callback",
                params={"error": "server_error", "state": ok["state"]},
            )
        assert failed.status_code == 502
        assert failed.json() == {"error": "provider_error"}


async def test_disallowed_policy_unknown_provider_and_unauthenticated_link(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            assert (
                await client.get(
                    "/oauth/fake/login", params={"policy": "mobile"}
                )
            ).status_code == 400
            assert (await client.get("/oauth/nope/login")).status_code == 404
            assert (
                await client.get("/oauth/nope/callback")
            ).status_code == 404
            assert (await client.post("/oauth/fake/link")).status_code == 401
            assert (await client.post("/oauth/fake/unlink")).status_code == 401


@pytest.mark.parametrize(
    "backend,scheme",
    [
        (Backend(BearerTransport(), TokenStrategy()), "Bearer"),
        (Backend(BasicTransport(), BasicStrategy()), "Basic"),
    ],
)
async def test_link_401_carries_www_authenticate_from_configured_backends(
    provider: OIDC, clock: MovableClock, backend: Backend, scheme: str
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(
            provider, clock, tokens=TokenSettings(backends=[backend])
        )
        async with client_for(make_app(auth)) as client:
            reply = await client.post("/oauth/fake/link")
        assert reply.status_code == 401
        assert reply.headers["www-authenticate"] == scheme


async def test_signed_in_user_links_another_account_and_browser_conflicts_redirect(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth, error_url="/sign-in")) as bob:
            await sign_in(bob, idp, sub="u-1", email="bob@example.com")
            query = await start_flow(bob, idp, "/oauth/fake/link", sub="u-2")
            linked = await bob.get("/oauth/fake/callback", params=query)
            assert linked.status_code == 303
        bob_user = await StarletteOAuthMember.find_one()
        assert bob_user is not None
        accounts = await auth.social_accounts(bob_user)
        assert sorted(a.subject for a in accounts) == ["u-1", "u-2"]

        async with client_for(make_app(auth, error_url="/sign-in")) as ann:
            await sign_in(ann, idp, sub="u-3", email="ann@example.com")
            conflict_query = await start_flow(
                ann, idp, "/oauth/fake/link", sub="u-1"
            )
            conflict = await ann.get(
                "/oauth/fake/callback", params=conflict_query
            )
        assert conflict.status_code == 303
        assert conflict.headers["location"] == "/sign-in?error=access_denied"
        assert "no-store" in conflict.headers.get("cache-control", "")


async def test_api_bearer_link_conflict_returns_409_json(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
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
        headers = await api_headers(auth, ann_user)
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
            conflict = await api.get(
                "/oauth/fake/callback",
                params={"code": code, "state": params["state"]},
                headers=headers,
            )
        assert conflict.status_code == 409
        assert conflict.json() == {"error": "access_denied"}


async def test_unlink_requires_csrf_blocks_last_method_and_404s_when_unlinked(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            await sign_in(client, idp)
            csrf = client.cookies.get("beanie_csrf") or ""
            last_method = await client.post(
                "/oauth/fake/unlink", headers={"X-CSRF-Token": csrf}
            )
            assert last_method.status_code == 409
            assert last_method.json()["detail"]["message"] == (
                "this is the only way to sign in"
            )
            assert (
                last_method.json()["detail"]["code"] == "last_sign_in_method"
            )

            user = await StarletteOAuthMember.find_one()
            assert user is not None
            await auth.link_account(
                user, ProviderIdentity(provider="github", subject="gh-1")
            )
            no_csrf = await client.post("/oauth/fake/unlink")
            assert no_csrf.status_code == 403
            assert no_csrf.json()["detail"]["code"] == "csrf"
            done = await client.post(
                "/oauth/fake/unlink", headers={"X-CSRF-Token": csrf}
            )
            assert done.status_code == 204
            assert [a.provider for a in await auth.social_accounts(user)] == [
                "github"
            ]

        bob = await auth.register(
            identifiers={"email": "bob@example.com"},
            password="a long password",
        )
        token = await auth.login(bob, policy="web")
        assert isinstance(token, Issued)
        async with client_for(make_app(auth)) as client:
            client.cookies.set("beanie_session", token.token)
            not_linked = await client.post(
                "/oauth/fake/unlink",
                json={"password": "a long password"},
                headers={"X-CSRF-Token": csrf_token(token.token)},
            )
        assert not_linked.status_code == 404


async def test_custom_prefix_and_setup_validation(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth, prefix="/auth/social")) as client:
            response = await client.get("/auth/social/fake/login")
            assert response.status_code == 303
            redirect_uri = parse_qs(
                urlparse(response.headers["location"]).query
            )["redirect_uri"]
            assert redirect_uri == [f"{BASE_URL}/auth/social/fake/callback"]
            assert (await client.get("/oauth/fake/login")).status_code == 404
        with pytest.raises(OAuthSetupError, match="base_url"):
            oauth_routes(auth, base_url="")
        with pytest.raises(OAuthSetupError, match="policy"):
            oauth_routes(auth, base_url=BASE_URL, policies=("nope",))


async def test_api_token_requires_account_link_right_and_matching_scope(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(
            provider,
            clock,
            rights=RightsSettings(
                roles=[Role(name="owner", rights={Authority.LINK_ACCOUNTS})]
            ),
        )
        async with client_for(make_app(auth)) as client:
            await sign_in(client, idp)
        user = await StarletteOAuthMember.find_one()
        assert user is not None
        await auth.link_account(
            user, ProviderIdentity(provider="github", subject="gh-1")
        )

        # Without the owner role, API tokens cannot link or unlink
        plain_headers = await api_headers(auth, user)
        async with client_for(make_app(auth)) as client:
            link_reply = await client.post(
                "/oauth/fake/link", headers=plain_headers
            )
            assert link_reply.status_code == 403
            assert link_reply.json()["detail"]["code"] == "not_allowed"
            unlink_reply = await client.post(
                "/oauth/fake/unlink", headers=plain_headers
            )
            assert unlink_reply.status_code == 403
            assert unlink_reply.json()["detail"]["code"] == "not_allowed"
        assert sorted(
            a.provider for a in await auth.social_accounts(user)
        ) == [
            "fake",
            "github",
        ]

        # With the owner role, full scope may unlink while narrow scope is 403
        await user.set({"roles": ["owner"]})
        owner_headers = await api_headers(auth, user)
        narrow_headers = await api_headers(
            auth,
            user,
            limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
        )
        async with client_for(make_app(auth)) as client:
            narrow = await client.post(
                "/oauth/fake/unlink", headers=narrow_headers
            )
            allowed = await client.post(
                "/oauth/fake/unlink", headers=owner_headers
            )
        assert narrow.status_code == 403
        assert narrow.json()["detail"]["code"] == "not_allowed"
        assert allowed.status_code == 204


async def test_domain_errors_serialize_as_json_with_beanie_error_handlers(
    provider: OIDC, clock: MovableClock
) -> None:
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
    ):
        auth = build_auth(provider, clock)
        async with client_for(make_app(auth)) as client:
            bad_policy = await client.get(
                "/oauth/fake/login", params={"policy": "mobile"}
            )
            bad_provider = await client.get("/oauth/nope/login")
            no_auth = await client.post("/oauth/fake/link")

        assert bad_policy.status_code == 400
        assert bad_policy.json() == {
            "detail": {
                "message": "unknown policy",
                "hint": "Ask for one of the policies the server offers.",
                "code": "unknown_policy",
            }
        }
        assert bad_provider.status_code == 404
        assert bad_provider.json() == {
            "detail": {
                "message": "unknown provider",
                "hint": "Use the name of a provider of this server.",
                "code": "unknown_provider",
            }
        }
        assert no_auth.status_code == 401
        assert no_auth.headers["www-authenticate"] == "Bearer"
        assert no_auth.json() == {
            "detail": {
                "message": "Not authenticated",
                "hint": "Sign in, then send the credential the challenge names.",
                "code": "unauthenticated",
            }
        }

        bare_app = Starlette(
            routes=oauth_routes(auth, base_url=BASE_URL),
            middleware=[
                Middleware(
                    AuthenticationMiddleware,
                    backend=StarletteBackend(auth),
                    on_error=on_error,
                )
            ],
        )
        async with client_for(bare_app) as bare_client:
            with pytest.raises(UnknownPolicyError):
                await bare_client.get(
                    "/oauth/fake/login", params={"policy": "mobile"}
                )
            with pytest.raises(UnknownProviderError):
                await bare_client.get("/oauth/nope/login")
            with pytest.raises(UnauthenticatedError):
                await bare_client.post("/oauth/fake/link")


async def test_link_route_succeeds_without_web_policy(
    provider: OIDC, idp: LocalOIDC, clock: MovableClock
) -> None:
    password = "a long enough password"
    async with init(
        StarletteOAuthMember,
        StarletteOAuthIdentifier,
        StarletteOAuthToken,
        StarletteOAuthSocial,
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
        headers = await api_headers(auth, user)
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
