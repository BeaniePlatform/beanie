"""CSRF enforcement for cookie credentials and cookie/CSRF setup checks in FastAPI and Starlette."""

from typing import Annotated, Any

import httpx2
import pytest
from fastapi import Depends, FastAPI
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from beanie._rights import Right
from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    Bearer,
    BearerTransport,
    BrowserSettings,
    CookieTransport,
    HeaderTransport,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    RightsSettings,
    Role,
    Session,
    SessionStrategy,
    Token,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.csrf import csrf_token
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.starlette import StarletteBackend, on_error, requires
from beanie.exceptions import AuthSetupError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
JWT = JWTConfig(
    secret="a-secret-of-at-least-thirty-two-bytes!",
    issuer="https://api.example.com",
    audience="api",
)


class Member(User):
    class Settings:
        name = "csrf_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "csrf_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "csrf_tokens"
        indexes = Token.Settings.indexes


def build_auth(backend: Backend | None = None, **extra: Any) -> Auth[Member]:
    backends = [backend] if backend is not None else None
    tokens_extra: dict[str, Any] = {}
    if backends is not None:
        tokens_extra["backends"] = backends
    if "tokens" not in extra:
        extra["tokens"] = TokenSettings(
            policies={
                "web": Session(),
                "api": Bearer(),
                "jwt": AccessRefresh(access_format="jwt"),
            },
            jwt=JWT,
            **tokens_extra,
        )
    extra.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email(), Identifiers.username()],
        rights=RightsSettings(
            roles=[Role(name="editor", rights={Right.READ, Right.EDIT})]
        ),
        **extra,
    )


def make_fastapi_app(auth: Auth[Member]) -> FastAPI:
    fa = FastAPIAuth(auth)
    can_edit = fa.require(Right.EDIT)
    current = fa.current_user()
    app = FastAPI()
    add_beanie_error_handlers(app)

    @app.post("/posts")
    async def create_post(
        user: Annotated[Member, Depends(can_edit)],
    ) -> dict[str, bool]:
        return {"ok": True}

    @app.get("/posts")
    async def list_posts(
        user: Annotated[Member, Depends(current)],
    ) -> list[str]:
        return []

    return app


def make_starlette_app(auth: Auth[Member]) -> Starlette:
    @requires(Right.EDIT)
    def create_post(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True})

    app = Starlette(
        routes=[Route("/posts", create_post, methods=["POST"])],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth),
                on_error=on_error,
            )
        ],
    )
    add_beanie_error_handlers(app)
    return app


def client_for(app: FastAPI | Starlette) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://test"
    )


COMBINATIONS: dict[str, tuple[Backend, str, bool]] = {
    "cookie+session": (
        Backend(CookieTransport("sid"), SessionStrategy()),
        "web",
        True,
    ),
    "cookie+api": (
        Backend(CookieTransport("sid"), TokenStrategy(kinds=("api",))),
        "api",
        True,
    ),
    "cookie+jwt": (
        Backend(CookieTransport("sid"), JWTStrategy()),
        "jwt",
        True,
    ),
    "header+api": (
        Backend(
            HeaderTransport("x-api-key"),
            TokenStrategy(kinds=("api",)),
            credential_source="client",
        ),
        "api",
        False,
    ),
    "bearer+jwt": (Backend(BearerTransport(), JWTStrategy()), "jwt", False),
}


async def prepare(
    name: str,
) -> tuple[Auth[Member], Issued, dict[str, dict[str, str]], bool]:
    backend, policy, in_cookie = COMBINATIONS[name]
    auth = build_auth(backend)
    user = await auth.register(
        identifiers={"email": "ann@example.com", "username": "ann"},
        password=PASSWORD,
        roles=["editor"],
    )
    issued = await auth.login(user, policy=policy)
    assert isinstance(issued, Issued)
    if name == "header+api":
        carried: dict[str, dict[str, str]] = {
            "headers": {"x-api-key": issued.token}
        }
    elif name == "bearer+jwt":
        carried = {"headers": {"authorization": f"Bearer {issued.token}"}}
    else:
        carried = {"cookies": {"sid": issued.token}}
    return auth, issued, carried, in_cookie


@pytest.mark.parametrize("name", list(COMBINATIONS))
async def test_fastapi_mutating_request_requires_csrf_for_cookie_credentials(
    name: str,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        auth, issued, carried, in_cookie = await prepare(name)
        async with client_for(make_fastapi_app(auth)) as client:
            for key, value in carried.get("cookies", {}).items():
                client.cookies.set(key, value)
            headers = carried.get("headers", {})
            without = await client.post("/posts", headers=headers)
            wrong = await client.post(
                "/posts", headers={**headers, "x-csrf-token": "nope"}
            )
            right = await client.post(
                "/posts",
                headers={**headers, "x-csrf-token": csrf_token(issued.token)},
            )
            reading = await client.get("/posts", headers=headers)
        expected = 403 if in_cookie else 200
        assert without.status_code == expected
        assert wrong.status_code == expected
        assert right.status_code == 200
        assert reading.status_code == 200


@pytest.mark.parametrize("name", list(COMBINATIONS))
async def test_starlette_mutating_request_requires_csrf_for_cookie_credentials(
    name: str,
) -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        auth, issued, carried, in_cookie = await prepare(name)
        async with client_for(make_starlette_app(auth)) as client:
            for key, value in carried.get("cookies", {}).items():
                client.cookies.set(key, value)
            headers = carried.get("headers", {})
            without = await client.post("/posts", headers=headers)
            right = await client.post(
                "/posts",
                headers={**headers, "x-csrf-token": csrf_token(issued.token)},
            )
        assert without.status_code == (403 if in_cookie else 200)
        assert right.status_code == 200


async def test_bearer_header_with_stray_cookie_needs_no_csrf() -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        auth, _issued, carried, _in_cookie = await prepare("bearer+jwt")
        async with client_for(make_fastapi_app(auth)) as client:
            client.cookies.set("sid", "junk")
            reply = await client.post("/posts", headers=carried["headers"])
        assert reply.status_code == 200


async def test_csrf_uses_token_of_accepted_cookie_backend() -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email(), Identifiers.username()],
            rights=RightsSettings(
                roles=[Role(name="editor", rights={Right.READ, Right.EDIT})]
            ),
            tokens=TokenSettings(
                backends=[
                    Backend(CookieTransport("sid"), SessionStrategy()),
                    Backend(
                        CookieTransport("key"), TokenStrategy(kinds=("api",))
                    ),
                ],
                policies={"web": Session(), "api": Bearer()},
            ),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com", "username": "ann"},
            password=PASSWORD,
            roles=["editor"],
        )
        api = await auth.login(user, policy="api")
        assert isinstance(api, Issued)
        async with client_for(make_fastapi_app(auth)) as client:
            client.cookies.set("sid", "not a session")
            client.cookies.set("key", api.token)
            wrong = await client.post(
                "/posts", headers={"x-csrf-token": csrf_token("not a session")}
            )
            right = await client.post(
                "/posts", headers={"x-csrf-token": csrf_token(api.token)}
            )
        assert wrong.status_code == 403
        assert right.status_code == 200


# -- BrowserSettings and cookie prefix setup checks --------------------------


def test_cookie_samesite_defaults_and_validation() -> None:
    auth = build_auth(COMBINATIONS["cookie+session"][0])
    assert FastAPIAuth(auth).cookie_samesite == "lax"

    for value in ("Lax", "STRICT", "none"):
        fa = FastAPIAuth(
            auth, browser_settings=BrowserSettings(cookie_samesite=value)
        )
        assert fa.cookie_samesite == value.lower()

    with pytest.raises(ValidationError, match="lax"):
        BrowserSettings(cookie_samesite="loose")
    with pytest.raises(ValidationError, match="csrf"):
        BrowserSettings(cookie_samesite="none", csrf=False)
    with pytest.raises(ValidationError, match="secure"):
        BrowserSettings(cookie_samesite="none", cookie_secure=False)


def test_csrf_cookie_name_cannot_match_session_cookie_name() -> None:
    with pytest.raises(AuthSetupError, match="beanie_session") as caught:
        FastAPIAuth(
            build_auth(),
            browser_settings=BrowserSettings(
                csrf_cookie_name="beanie_session"
            ),
        )
    assert "csrf_cookie_name" in (caught.value.beanie_hint or "")

    with pytest.raises(AuthSetupError, match="sid") as caught:
        FastAPIAuth(
            build_auth(tokens=TokenSettings(cookie_name="sid")),
            browser_settings=BrowserSettings(csrf_cookie_name="sid"),
        )
    assert "csrf_cookie_name" in (caught.value.beanie_hint or "")


def test_host_and_secure_cookie_prefix_setup_checks() -> None:
    host_auth = build_auth(tokens=TokenSettings(cookie_name="__Host-sid"))
    assert FastAPIAuth(host_auth).auth.cookie_name == "__Host-sid"
    with pytest.raises(AuthSetupError, match="Domain") as caught:
        FastAPIAuth(
            host_auth,
            browser_settings=BrowserSettings(cookie_domain="example.com"),
        )
    assert "cookie_domain=None" in (caught.value.beanie_hint or "")

    with pytest.raises(AuthSetupError, match="Secure") as caught:
        FastAPIAuth(
            host_auth,
            browser_settings=BrowserSettings(cookie_secure=False),
        )
    assert "cookie_secure=True" in (caught.value.beanie_hint or "")

    with pytest.raises(AuthSetupError, match="path") as caught:
        FastAPIAuth(
            host_auth,
            browser_settings=BrowserSettings(cookie_path="/app"),
        )
    assert "cookie_path='/'" in (caught.value.beanie_hint or "")

    for prefix in ("__host-", "__HOST-", "__Host-"):
        with pytest.raises(AuthSetupError, match="Domain") as caught:
            FastAPIAuth(
                build_auth(tokens=TokenSettings(cookie_name=f"{prefix}sid")),
                browser_settings=BrowserSettings(cookie_domain="example.com"),
            )
        assert "cookie_domain=None" in (caught.value.beanie_hint or "")

    for prefix in ("__Secure-", "__SECURE-", "__secure-"):
        sec_auth = build_auth(tokens=TokenSettings(cookie_name=f"{prefix}sid"))
        with pytest.raises(AuthSetupError, match="Secure") as caught:
            FastAPIAuth(
                sec_auth,
                browser_settings=BrowserSettings(cookie_secure=False),
            )
        assert "cookie_secure=True" in (caught.value.beanie_hint or "")
        assert FastAPIAuth(
            sec_auth,
            browser_settings=BrowserSettings(cookie_domain="example.com"),
        )

    # CSRF cookie follows the same prefix rules when enabled, ignored when off
    with pytest.raises(AuthSetupError, match="Domain") as caught:
        FastAPIAuth(
            build_auth(),
            browser_settings=BrowserSettings(
                csrf_cookie_name="__Host-csrf", cookie_domain="example.com"
            ),
        )
    assert "cookie_domain=None" in (caught.value.beanie_hint or "")

    with pytest.raises(AuthSetupError, match="Secure") as caught:
        FastAPIAuth(
            build_auth(),
            browser_settings=BrowserSettings(
                csrf_cookie_name="__Secure-csrf", cookie_secure=False
            ),
        )
    assert "cookie_secure=True" in (caught.value.beanie_hint or "")
    assert FastAPIAuth(
        build_auth(),
        browser_settings=BrowserSettings(
            csrf=False,
            csrf_cookie_name="__Host-csrf",
            cookie_domain="example.com",
        ),
    )
