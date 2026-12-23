"""Expired, revoked, and junk session cookies in Starlette and FastAPI adapters."""

from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from fastapi import Depends, FastAPI
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from beanie._rights import Right
from beanie.auth import (
    Auth,
    AuthResult,
    Backend,
    Bearer,
    BearerTransport,
    BrowserSettings,
    CookieTransport,
    Identifier,
    Identifiers,
    Issued,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    RightsSettings,
    Role,
    Secrets,
    Session,
    SessionStrategy,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth._web import set_browser_session_cookies
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.oauth import OIDC
from beanie.auth.starlette import (
    StarletteBackend,
    add_beanie_error_handlers,
    on_error,
    requires,
)
from tests.support.auth_providers import MovableClock
from tests.support.database import init
from tests.support.oauth_providers import ISSUER, serve_oidc

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
OAUTH_SECRET = "s" * 40
UNAUTHENTICATED_DETAIL = {
    "message": "Not authenticated",
    "hint": "Sign in, then send the credential the challenge names.",
    "code": "unauthenticated",
}


class SessionCookieAccount(User):
    pass


class SessionCookieIdentifier(Identifier):
    pass


class SessionCookieToken(Token):
    pass


class SessionCookieSocial(SocialAccount):
    pass


def set_cookie_headers_for(response: httpx2.Response, name: str) -> list[str]:
    prefix = f"{name}="
    return [
        header
        for header in response.headers.get_list("set-cookie")
        if header.startswith(prefix)
    ]


def assert_unauthenticated_401(
    response: httpx2.Response, *, challenge: str = "Bearer"
) -> None:
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == challenge
    assert response.json()["detail"] == UNAUTHENTICATED_DETAIL


def assert_cookie_cleared(
    response: httpx2.Response,
    name: str,
    *,
    path: str = "/",
    domain: str | None = None,
    secure: bool = True,
    httponly: bool = True,
    samesite: str = "lax",
) -> None:
    matched = set_cookie_headers_for(response, name)
    assert len(matched) == 1, (
        f"Expected one Set-Cookie clearing {name!r}, got {response.headers.get_list('set-cookie')!r}"
    )
    pair = matched[0].split(";", 1)[0]
    assert pair in (f"{name}=", f'{name}=""'), matched[0]
    lower = matched[0].lower()
    assert "max-age=0" in lower, matched[0]
    assert f"path={path.lower()}" in lower, matched[0]
    assert f"samesite={samesite.lower()}" in lower, matched[0]
    if secure:
        assert "secure" in lower, matched[0]
    else:
        assert "secure" not in lower, matched[0]
    if httponly:
        assert "httponly" in lower, matched[0]
    else:
        assert "httponly" not in lower, matched[0]
    if domain is not None:
        assert f"domain={domain.lower()}" in lower, matched[0]
    else:
        assert "domain=" not in lower, matched[0]


def assert_session_and_csrf_cleared(
    response: httpx2.Response,
    *,
    session_name: str = "beanie_session",
    csrf_name: str = "beanie_csrf",
    path: str = "/",
    domain: str | None = None,
    secure: bool = True,
    samesite: str = "lax",
    csrf: bool = True,
) -> None:
    assert_cookie_cleared(
        response,
        session_name,
        path=path,
        domain=domain,
        secure=secure,
        httponly=True,
        samesite=samesite,
    )
    if csrf:
        assert_cookie_cleared(
            response,
            csrf_name,
            path=path,
            domain=domain,
            secure=secure,
            httponly=False,
            samesite=samesite,
        )
    else:
        assert set_cookie_headers_for(response, csrf_name) == []


def assert_fresh_cookie_kept(response: httpx2.Response, name: str) -> None:
    headers = set_cookie_headers_for(response, name)
    assert len(headers) == 1, (
        f"Expected one fresh Set-Cookie for {name!r}, got {response.headers.get_list('set-cookie')!r}"
    )
    pair = headers[0].split(";", 1)[0]
    assert pair not in (f"{name}=", f'{name}=""'), headers[0]
    assert "max-age=0" not in headers[0].lower(), headers[0]


def make_auth(
    clock: MovableClock,
    *,
    backends: list[Backend] | None = None,
    social: SocialSettings | None = None,
) -> Auth[SessionCookieAccount]:
    token_kwargs: dict[str, Any] = {
        "policies": {"web": Session(), "api": Bearer()},
    }
    if backends is not None:
        token_kwargs["backends"] = backends
    kwargs: dict[str, Any] = {
        "user_model": SessionCookieAccount,
        "identifier_model": SessionCookieIdentifier,
        "token_model": SessionCookieToken,
        "hasher": PasswordHasher(scrypt_n=2**12),
        "identifiers": [Identifiers.email()],
        "clock": clock,
        "tokens": TokenSettings(**token_kwargs),
        "rights": RightsSettings(
            roles=[Role(name="reader", rights=frozenset({Right.READ}))]
        ),
        "mfa": MFARealm.disabled(),
    }
    if social is not None:
        kwargs["social"] = social
        kwargs["secrets"] = Secrets(current=OAUTH_SECRET)
    return Auth(**kwargs)


def make_starlette_app(
    auth: Auth[SessionCookieAccount],
    *,
    browser_settings: BrowserSettings | None = None,
    prefix: str = "",
) -> Starlette:
    settings = browser_settings or BrowserSettings()

    def public(request: Request) -> JSONResponse:
        return JSONResponse({"authenticated": request.user.is_authenticated})

    def login_page(request: Request) -> JSONResponse:
        return JSONResponse({"login": True})

    async def login_submit(request: Request) -> Response:
        user = await auth.authenticate("ann@example.com", PASSWORD)
        assert user is not None
        issued = await auth.login(user, policy="web")
        assert isinstance(issued, Issued)
        policy = auth.policies["web"]
        assert isinstance(policy, Session)
        response = Response(status_code=204)
        set_browser_session_cookies(
            response,
            settings=settings,
            cookie_name=auth.cookie_name,
            issued=issued,
            policy=policy,
        )
        return response

    def logout_route(request: Request) -> JSONResponse:
        return JSONResponse({"logged_out": True})

    @requires(Right.READ)
    def protected(request: Request) -> JSONResponse:
        return JSONResponse({"user": request.user.identity})

    @requires(Right.READ, redirect="login")
    def protected_page(request: Request) -> JSONResponse:
        return JSONResponse({"user": request.user.identity})

    app = Starlette(
        routes=[
            Route(f"{prefix}/public", public),
            Route(
                f"{prefix}/login", login_page, methods=["GET"], name="login"
            ),
            Route(f"{prefix}/login", login_submit, methods=["POST"]),
            Route(f"{prefix}/logout", logout_route, methods=["POST"]),
            Route(f"{prefix}/protected", protected),
            Route(f"{prefix}/protected-page", protected_page),
        ],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth, browser_settings=settings),
                on_error=on_error,
            )
        ],
    )
    add_beanie_error_handlers(app)
    add_beanie_error_handlers(app)
    return app


def make_fastapi_app(
    auth: Auth[SessionCookieAccount],
    *,
    browser_settings: BrowserSettings | None = None,
    prefix: str = "",
) -> FastAPI:
    fa = FastAPIAuth(auth, browser_settings=browser_settings)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(), prefix=f"{prefix}/auth")

    @app.get(f"{prefix}/optional-user")
    async def optional_user(
        user: Annotated[
            SessionCookieAccount | None,
            Depends(fa.current_user(optional=True)),
        ],
    ) -> dict[str, Any]:
        return {"user": None if user is None else str(user.id)}

    @app.get(f"{prefix}/optional-principal")
    async def optional_principal(
        principal: Annotated[
            AuthResult[SessionCookieAccount] | None,
            Depends(fa.current_principal(optional=True)),
        ],
    ) -> dict[str, Any]:
        return {
            "principal": None if principal is None else str(principal.user.id)
        }

    @app.get(f"{prefix}/protected")
    async def protected(
        user: Annotated[SessionCookieAccount, Depends(fa.current_user())],
    ) -> dict[str, str]:
        return {"user": str(user.id)}

    @app.get(f"{prefix}/guarded")
    async def guarded(
        user: Annotated[SessionCookieAccount, Depends(fa.require(Right.READ))],
    ) -> dict[str, str]:
        return {"user": str(user.id)}

    return app


def client_for(app: Any, *, base_url: str = BASE_URL) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=base_url,
        follow_redirects=False,
    )


async def prepare_stale_token(
    auth: Auth[SessionCookieAccount],
    user: SessionCookieAccount,
    clock: MovableClock,
    kind: str,
) -> str:
    if kind == "junk":
        return "not-a-valid-session-cookie"
    issued = await auth.login(user, policy="web")
    assert isinstance(issued, Issued)
    if kind == "idle_expired":
        clock.advance(hours=3)
    elif kind == "revoked":
        await auth.logout(issued.token)
    else:
        raise ValueError(f"Unknown stale token kind: {kind!r}")
    return issued.token


async def test_starlette_idle_expired_session_cookie_allows_public_routes_and_clears_cookie() -> (
    None
):
    clock = MovableClock()
    auth = make_auth(clock)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["reader"],
        )
        valid_session = await auth.login(user, policy="web")
        assert isinstance(valid_session, Issued)
        app = make_starlette_app(auth)

        # Control: valid cookie and no cookie do not emit Set-Cookie deletion headers.
        async with client_for(app) as client:
            anon_public = await client.get("/public")
            assert anon_public.status_code == 200
            assert anon_public.json() == {"authenticated": False}
            assert anon_public.headers.get_list("set-cookie") == []

            anon_protected = await client.get("/protected")
            assert_unauthenticated_401(anon_protected)
            assert anon_protected.headers.get_list("set-cookie") == []

            client.cookies.set("beanie_session", valid_session.token)
            valid_public = await client.get("/public")
            assert valid_public.status_code == 200
            assert valid_public.json() == {"authenticated": True}
            assert valid_public.headers.get_list("set-cookie") == []

            valid_protected = await client.get("/protected")
            assert valid_protected.status_code == 200
            assert valid_protected.json() == {"user": str(user.id)}
            assert valid_protected.headers.get_list("set-cookie") == []

        async with client_for(app) as client:
            login_res = await client.post("/login")
            assert login_res.status_code == 204
            expired_token = client.cookies.get("beanie_session")
            assert expired_token is not None
            clock.advance(hours=3)

            public_reply = await client.get("/public")
            assert public_reply.status_code == 200
            assert public_reply.json() == {"authenticated": False}
            assert_session_and_csrf_cleared(public_reply)

            # Browser jar removed the cleared cookie; next request sends no Set-Cookie.
            second_public = await client.get("/public")
            assert second_public.status_code == 200
            assert second_public.json() == {"authenticated": False}
            assert second_public.headers.get_list("set-cookie") == []

            client.cookies.set("beanie_session", expired_token)
            missing = await client.get("/does-not-exist")
            assert missing.status_code == 404
            assert_session_and_csrf_cleared(missing)

            client.cookies.set("beanie_session", expired_token)
            login_reply = await client.get("/login")
            assert login_reply.status_code == 200
            assert_session_and_csrf_cleared(login_reply)

            client.cookies.set("beanie_session", expired_token)
            logout_reply = await client.post("/logout")
            assert logout_reply.status_code == 200
            assert_session_and_csrf_cleared(logout_reply)

            client.cookies.set("beanie_session", expired_token)
            protected_reply = await client.get("/protected")
            assert_unauthenticated_401(protected_reply)
            assert_session_and_csrf_cleared(protected_reply)

            client.cookies.set("beanie_session", expired_token)
            redirect_reply = await client.get("/protected-page")
            assert redirect_reply.status_code == 303
            assert redirect_reply.headers["location"].endswith(
                "/login?next=%2Fprotected-page"
            )
            assert_session_and_csrf_cleared(redirect_reply)


@pytest.mark.parametrize("kind", ["revoked", "junk"])
async def test_starlette_revoked_and_junk_session_cookie_handled_and_cleared(
    kind: str,
) -> None:
    clock = MovableClock()
    auth = make_auth(clock)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["reader"],
        )
        dead_token = await prepare_stale_token(auth, user, clock, kind)
        app = make_starlette_app(auth)

        async with client_for(app) as client:
            client.cookies.set("beanie_session", dead_token)
            public_reply = await client.get("/public")
            assert public_reply.status_code == 200
            assert public_reply.json() == {"authenticated": False}
            assert_session_and_csrf_cleared(public_reply)

            client.cookies.set("beanie_session", dead_token)
            missing = await client.get("/does-not-exist")
            assert missing.status_code == 404
            assert_session_and_csrf_cleared(missing)

            client.cookies.set("beanie_session", dead_token)
            protected_reply = await client.get("/protected")
            assert_unauthenticated_401(protected_reply)
            assert_session_and_csrf_cleared(protected_reply)


@pytest.mark.parametrize("adapter", ["starlette", "fastapi"])
async def test_clears_stale_cookie_with_custom_browser_settings_and_cookie_name(
    adapter: str,
) -> None:
    clock = MovableClock()
    settings = BrowserSettings(
        cookie_path="/app",
        cookie_domain="app.example.test",
        cookie_secure=True,
        cookie_samesite="strict",
        csrf_cookie_name="app_csrf",
    )
    auth = make_auth(
        clock,
        backends=[
            Backend(CookieTransport("app_sid"), SessionStrategy()),
            Backend(BearerTransport(), TokenStrategy()),
        ],
    )
    async with init(*auth.models):
        app: Any = (
            make_starlette_app(auth, browser_settings=settings, prefix="/app")
            if adapter == "starlette"
            else make_fastapi_app(
                auth, browser_settings=settings, prefix="/app"
            )
        )
        open_path = (
            "/app/public" if adapter == "starlette" else "/app/optional-user"
        )
        async with client_for(app) as client:
            client.cookies.set("app_sid", "junk-cookie-value")
            reply = await client.get(open_path)
            assert reply.status_code == 200
            assert_session_and_csrf_cleared(
                reply,
                session_name="app_sid",
                csrf_name="app_csrf",
                path="/app",
                domain="app.example.test",
                secure=True,
                samesite="strict",
                csrf=True,
            )

            client.cookies.set("app_sid", "junk-cookie-value")
            protected = await client.get("/app/protected")
            assert_unauthenticated_401(protected)
            assert_session_and_csrf_cleared(
                protected,
                session_name="app_sid",
                csrf_name="app_csrf",
                path="/app",
                domain="app.example.test",
                secure=True,
                samesite="strict",
                csrf=True,
            )


@pytest.mark.parametrize("adapter", ["starlette", "fastapi"])
async def test_clears_stale_cookie_respects_csrf_false_and_cookie_secure_false(
    adapter: str,
) -> None:
    clock = MovableClock()
    settings = BrowserSettings(
        csrf=False,
        cookie_secure=False,
        cookie_path="/plain",
        cookie_samesite="lax",
    )
    auth = make_auth(clock)
    async with init(*auth.models):
        app: Any = (
            make_starlette_app(
                auth, browser_settings=settings, prefix="/plain"
            )
            if adapter == "starlette"
            else make_fastapi_app(
                auth, browser_settings=settings, prefix="/plain"
            )
        )
        open_path = (
            "/plain/public"
            if adapter == "starlette"
            else "/plain/optional-user"
        )
        async with client_for(
            app, base_url="http://app.example.test"
        ) as client:
            client.cookies.set("beanie_session", "junk-cookie-value")
            client.cookies.set("beanie_csrf", "leftover-csrf")
            reply = await client.get(open_path)
            assert reply.status_code == 200
            assert_session_and_csrf_cleared(
                reply,
                path="/plain",
                domain=None,
                secure=False,
                samesite="lax",
                csrf=False,
            )

            client.cookies.set("beanie_session", "junk-cookie-value")
            protected = await client.get("/plain/protected")
            assert_unauthenticated_401(protected)
            assert_session_and_csrf_cleared(
                protected,
                path="/plain",
                domain=None,
                secure=False,
                samesite="lax",
                csrf=False,
            )


async def test_starlette_login_with_stale_cookie_keeps_fresh_session_cookie() -> (
    None
):
    clock = MovableClock()
    auth = make_auth(clock)
    async with init(*auth.models):
        await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["reader"],
        )
        app = make_starlette_app(auth)
        async with client_for(app) as client:
            client.cookies.set("beanie_session", "junk-dead-session")
            client.cookies.set("beanie_csrf", "junk-dead-csrf")
            reply = await client.post("/login")
            assert reply.status_code == 204
            assert_fresh_cookie_kept(reply, "beanie_session")
            assert_fresh_cookie_kept(reply, "beanie_csrf")

            # The freshly issued session cookie authenticates subsequent requests.
            public_reply = await client.get("/public")
            assert public_reply.status_code == 200
            assert public_reply.json() == {"authenticated": True}
            assert public_reply.headers.get_list("set-cookie") == []


@pytest.mark.parametrize("kind", ["idle_expired", "revoked", "junk"])
async def test_fastapi_stale_session_cookie_optional_protected_and_logout(
    kind: str,
) -> None:
    clock = MovableClock()
    auth = make_auth(clock)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["reader"],
        )
        valid_session = await auth.login(user, policy="web")
        assert isinstance(valid_session, Issued)
        app = make_fastapi_app(auth)

        # Control: no cookie and valid cookie do not emit Set-Cookie headers.
        async with client_for(app) as client:
            for path, expected in (
                ("/optional-user", {"user": None}),
                ("/optional-principal", {"principal": None}),
            ):
                anon = await client.get(path)
                assert anon.status_code == 200
                assert anon.json() == expected
                assert anon.headers.get_list("set-cookie") == []

            for path in ("/protected", "/guarded"):
                anon_denied = await client.get(path)
                assert_unauthenticated_401(anon_denied)
                assert anon_denied.headers.get_list("set-cookie") == []

            client.cookies.set("beanie_session", valid_session.token)
            for path in (
                "/optional-user",
                "/optional-principal",
                "/protected",
                "/guarded",
                "/auth/me",
            ):
                ok = await client.get(path)
                assert ok.status_code == 200
                assert ok.headers.get_list("set-cookie") == []

        dead_token = await prepare_stale_token(auth, user, clock, kind)

        async with client_for(app) as client:
            client.cookies.set("beanie_session", dead_token)
            opt_user = await client.get("/optional-user")
            assert opt_user.status_code == 200
            assert opt_user.json() == {"user": None}
            assert_session_and_csrf_cleared(opt_user)

            client.cookies.set("beanie_session", dead_token)
            opt_principal = await client.get("/optional-principal")
            assert opt_principal.status_code == 200
            assert opt_principal.json() == {"principal": None}
            assert_session_and_csrf_cleared(opt_principal)

            client.cookies.set("beanie_session", dead_token)
            protected = await client.get("/protected")
            assert_unauthenticated_401(protected)
            assert_session_and_csrf_cleared(protected)

            client.cookies.set("beanie_session", dead_token)
            guarded = await client.get("/guarded")
            assert_unauthenticated_401(guarded)
            assert_session_and_csrf_cleared(guarded)

            client.cookies.set("beanie_session", dead_token)
            logout = await client.post("/auth/logout")
            assert logout.status_code == 204
            assert_session_and_csrf_cleared(logout)


async def test_fastapi_oauth_callback_succeeds_with_ended_session_cookie(
    tmp_path: Path,
) -> None:
    clock = MovableClock()
    async with serve_oidc(tmp_path) as (idp, routing):
        provider = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=idp.client_id,
            client_secret=idp.client_secret,
            transport=routing,
        )
        authenticators: list[Any] = [provider]
        auth = make_auth(
            clock,
            social=SocialSettings(
                social_model=SessionCookieSocial,
                authenticators=authenticators,
                link_policy=LinkPolicy(create=True, link_by_email=True),
            ),
        )
        async with init(*auth.models):
            fa = FastAPIAuth(auth)
            app = FastAPI()
            add_beanie_error_handlers(app)
            app.include_router(fa.router(), prefix="/auth")
            app.include_router(fa.oauth_router(base_url=BASE_URL))

            async with client_for(app) as client:
                # First sign-in through OAuth
                start_one = await client.get("/oauth/fake/login")
                assert start_one.status_code == 303
                query_one = parse_qs(
                    urlparse(start_one.headers["location"]).query
                )
                code_one = idp.authorize(
                    redirect_uri=CALLBACK,
                    nonce=query_one["nonce"][0],
                    code_challenge=query_one["code_challenge"][0],
                    sub="user-1",
                    email="ann@example.com",
                )
                cb_one = await client.get(
                    "/oauth/fake/callback",
                    params={"code": code_one, "state": query_one["state"][0]},
                )
                assert cb_one.status_code == 303
                old_cookie = client.cookies.get("beanie_session")
                assert old_cookie is not None

                # End session server-side while browser keeps the old cookie
                await auth.logout(old_cookie)

                # Start a fresh OAuth sign-in while still holding the dead cookie
                start_two = await client.get("/oauth/fake/login")
                assert start_two.status_code == 303
                query_two = parse_qs(
                    urlparse(start_two.headers["location"]).query
                )
                code_two = idp.authorize(
                    redirect_uri=CALLBACK,
                    nonce=query_two["nonce"][0],
                    code_challenge=query_two["code_challenge"][0],
                    sub="user-1",
                    email="ann@example.com",
                )
                cb_two = await client.get(
                    "/oauth/fake/callback",
                    params={"code": code_two, "state": query_two["state"][0]},
                )
                assert cb_two.status_code == 303
                assert cb_two.headers["location"] == "/"
                assert_fresh_cookie_kept(cb_two, "beanie_session")
                assert_fresh_cookie_kept(cb_two, "beanie_csrf")

                me = await client.get("/auth/me")
                assert me.status_code == 200
                assert me.headers.get_list("set-cookie") == []


@pytest.mark.parametrize("adapter", ["starlette", "fastapi"])
async def test_stale_cookie_with_bearer_credential_preserves_bearer_behavior(
    adapter: str,
) -> None:
    clock = MovableClock()
    auth = make_auth(clock)
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["reader"],
        )
        api_token = await auth.login(user, policy="api")
        assert isinstance(api_token, Issued)
        app: Any = (
            make_starlette_app(auth)
            if adapter == "starlette"
            else make_fastapi_app(auth)
        )
        open_paths = (
            ("/public",)
            if adapter == "starlette"
            else ("/optional-user", "/optional-principal")
        )

        async with client_for(app) as client:
            client.cookies.set("beanie_session", "junk-dead-session")

            # Stale cookie + refused Bearer must still return 401 invalid_token (never 200).
            for path in (*open_paths, "/protected"):
                refused = await client.get(
                    path, headers={"authorization": "Bearer bad-token"}
                )
                assert_unauthenticated_401(
                    refused, challenge='Bearer error="invalid_token"'
                )
                assert refused.headers.get_list("set-cookie") == []

            # Stale cookie + valid Bearer must still authenticate cleanly.
            for path in (*open_paths, "/protected"):
                ok = await client.get(
                    path,
                    headers={"authorization": f"Bearer {api_token.token}"},
                )
                assert ok.status_code == 200
                assert ok.headers.get_list("set-cookie") == []
