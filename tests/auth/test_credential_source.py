"""HeaderTransport credential_source, ambient marking, CSRF check, and Session challenge."""

import base64
from typing import Annotated, Any

import httpx2
import pytest
from fastapi import Depends, FastAPI
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from beanie._rights import Right
from beanie.auth import (
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Bearer,
    BearerTransport,
    CookieTransport,
    HeaderTransport,
    Identifier,
    Identifiers,
    Issued,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    RightsSettings,
    Role,
    Session,
    SessionStrategy,
    Token,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.starlette import StarletteBackend, on_error, requires
from beanie.exceptions import AuthSetupError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.database import init

pytestmark = pytest.mark.feature

HOST = "app.example.com"
PASSWORD = "a long enough password"


class SourceMember(User):
    pass


class SourceIdentifier(Identifier):
    pass


class SourceToken(Token):
    pass


def make_auth(backends: list[Backend]) -> Auth[SourceMember]:
    return Auth(
        user_model=SourceMember,
        identifier_model=SourceIdentifier,
        token_model=SourceToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        rights=RightsSettings(
            roles=[Role(name="editor", rights={Right.EDIT})]
        ),
        tokens=TokenSettings(
            policies={"web": Session(), "api": Bearer()}, backends=backends
        ),
        mfa=MFARealm.disabled(),
    )


def test_header_backend_credential_source_validation() -> None:
    with pytest.raises(AuthSetupError) as missing:
        Backend(HeaderTransport("X-Api-Key"), TokenStrategy())
    assert "credential_source" in str(missing.value)
    assert "credential_source=gateway or client" in (
        missing.value.beanie_hint or ""
    )

    with pytest.raises(AuthSetupError) as unknown:
        Backend(
            HeaderTransport("X-Api-Key"),
            TokenStrategy(),
            **{"credential_source": "browser"},
        )
    assert "browser" in str(unknown.value)
    assert "gateway" in (unknown.value.beanie_hint or "")

    for transport, strategy in (
        (BasicTransport(), BasicStrategy()),
        (BearerTransport(), TokenStrategy()),
        (CookieTransport("sid"), SessionStrategy()),
    ):
        for source in ("gateway", "client"):
            with pytest.raises(AuthSetupError) as disallowed:
                Backend(transport, strategy, **{"credential_source": source})
            assert "credential_source" in str(disallowed.value)
            assert "HeaderTransport" in (disallowed.value.beanie_hint or "")

    for backend in (
        Backend(
            HeaderTransport("X-User"),
            TokenStrategy(),
            credential_source="gateway",
        ),
        Backend(BasicTransport(), BasicStrategy()),
        Backend(BearerTransport(), TokenStrategy()),
        Backend(CookieTransport("sid"), SessionStrategy()),
    ):
        assert not hasattr(backend, "ambient")


async def test_principal_ambient_flag_follows_transport_and_source() -> None:
    cases: list[tuple[Backend, dict[str, str], bool]] = [
        (
            Backend(
                HeaderTransport("X-User"),
                TokenStrategy(),
                credential_source="gateway",
            ),
            {"x-user": "TOKEN"},
            True,
        ),
        (
            Backend(
                HeaderTransport("X-Api-Key"),
                TokenStrategy(),
                credential_source="client",
            ),
            {"x-api-key": "TOKEN"},
            False,
        ),
        (
            Backend(BearerTransport(), TokenStrategy()),
            {"authorization": "Bearer TOKEN"},
            False,
        ),
    ]
    for backend, headers, expected_ambient in cases:
        auth = make_auth([backend])
        async with init(*auth.models):
            user = await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
            issued = await auth.login(user, policy="api")
            assert isinstance(issued, Issued)
            found = await backend.identify(
                auth,
                RequestInfo(
                    headers={
                        k: v.replace("TOKEN", issued.token)
                        for k, v in headers.items()
                    }
                ),
            )
            assert found.principal is not None
            assert found.principal.ambient is expected_ambient

    # Cookie carries cookie name and is not ambient
    cookie_backend = Backend(CookieTransport("sid"), SessionStrategy())
    cookie_auth = make_auth([cookie_backend])
    async with init(*cookie_auth.models):
        user = await cookie_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        web = await cookie_auth.login(user, policy="web")
        assert isinstance(web, Issued)
        found_cookie = await cookie_backend.identify(
            cookie_auth, RequestInfo(cookies={"sid": web.token})
        )
        assert found_cookie.principal is not None
        assert found_cookie.principal.cookie == "sid"
        assert found_cookie.principal.ambient is False

    # Basic is always ambient
    basic_auth = make_auth([Backend(BasicTransport(), BasicStrategy())])
    async with init(*basic_auth.models):
        await basic_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        raw = base64.b64encode(f"ann@example.com:{PASSWORD}".encode()).decode()
        found_basic = await basic_auth.backends[0].identify(
            basic_auth, RequestInfo(headers={"authorization": f"Basic {raw}"})
        )
        assert found_basic.principal is not None
        assert found_basic.principal.ambient is True


async def test_gateway_header_checks_cross_site_while_client_header_does_not() -> (
    None
):
    async def run_post(source: str) -> tuple[int, int, str]:
        auth = make_auth(
            [
                Backend(
                    HeaderTransport("X-Api-Key"),
                    TokenStrategy(kinds=("api",)),
                    **{"credential_source": source},
                )
            ]
        )
        async with init(*auth.models):
            user = await auth.register(
                identifiers={"email": "ann@example.com"},
                password=PASSWORD,
                roles=["editor"],
            )
            issued = await auth.login(user, policy="api")
            assert isinstance(issued, Issued)
            fa = FastAPIAuth(auth)
            can_edit = fa.require(Right.EDIT)
            app = FastAPI()
            add_beanie_error_handlers(app)

            @app.post("/posts")
            def change(
                member: Annotated[SourceMember, Depends(can_edit)],
            ) -> dict[str, bool]:
                return {"ok": True}

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url=f"https://{HOST}",
            ) as client:
                cross = await client.post(
                    "/posts",
                    headers={
                        "X-Api-Key": issued.token,
                        "Sec-Fetch-Site": "cross-site",
                    },
                )
                unauth = await client.post("/posts")
            return (
                cross.status_code,
                unauth.status_code,
                unauth.headers["www-authenticate"],
            )

    gw_status, _, _ = await run_post("gateway")
    assert gw_status == 403
    client_status, unauth_status, challenge = await run_post("client")
    assert client_status == 200
    assert unauth_status == 401
    assert challenge == "Session"


async def test_cookie_only_app_answers_with_session_challenge_on_both_adapters() -> (
    None
):
    auth = make_auth([Backend(CookieTransport("sid"), SessionStrategy())])
    async with init(*auth.models):
        fa = FastAPIAuth(auth)
        f_app = FastAPI()
        add_beanie_error_handlers(f_app)

        @f_app.get("/me")
        async def f_me(
            member: Annotated[SourceMember, Depends(fa.current_user())],
        ) -> dict[str, Any]:
            return {}

        @requires("post:read")
        def s_me(request: Request) -> JSONResponse:
            return JSONResponse({})

        s_app = Starlette(
            routes=[Route("/me", s_me)],
            middleware=[
                Middleware(
                    AuthenticationMiddleware,
                    backend=StarletteBackend(auth),
                    on_error=on_error,
                )
            ],
        )
        add_beanie_error_handlers(s_app)

        for app in (f_app, s_app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="https://test",
            ) as client:
                reply = await client.get("/me")
            assert reply.status_code == 401
            assert reply.headers["www-authenticate"] == "Session"
