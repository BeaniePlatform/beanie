"""Browser origin checks for ambient backends run before Auth.identify side effects."""

import base64
from dataclasses import dataclass, field
from pathlib import Path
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

from beanie.auth import (
    Auth,
    AuthResult,
    Backend,
    BasicStrategy,
    BasicTransport,
    Credential,
    HeaderTransport,
    Hooks,
    Identified,
    Identifier,
    Identifiers,
    LinkPolicy,
    LoginThrottle,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.external import Create
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.starlette import StarletteBackend, on_error
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import (
    EXTERNAL_PROVIDER,
    LocalIdP,
    ProviderClock,
    serve_idp,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
APP_ORIGIN = "http://app.test"
EVIL_ORIGIN = "https://evil.example"


class OriginMember(User):
    pass


class OriginIdentifier(Identifier):
    pass


class OriginToken(Token):
    pass


class OriginSocial(SocialAccount):
    pass


@dataclass
class CountingStrategy:
    member: OriginMember
    calls: int = 0
    seen_values: list[str] = field(default_factory=list)

    async def identify(
        self, auth: Any, credential: Credential, request: RequestInfo
    ) -> Identified:
        self.calls += 1
        self.seen_values.append(credential.value)
        return Identified(
            AuthResult(user=self.member, method="gateway"),
            None,
            credential,
            None,
        )


def make_fastapi_app(auth: Auth[OriginMember]) -> FastAPI:
    app = FastAPI()
    add_beanie_error_handlers(app)
    adapter = FastAPIAuth(auth)
    current_user = adapter.current_user()

    @app.get("/read")
    async def read_endpoint(
        user: Annotated[OriginMember, Depends(current_user)],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    @app.post("/mutate")
    async def mutate_endpoint(
        user: Annotated[OriginMember, Depends(current_user)],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    return app


def make_starlette_app(auth: Auth[OriginMember]) -> Starlette:
    def handle(request: Request) -> JSONResponse:
        if not request.user.is_authenticated:
            return JSONResponse({"detail": "unauthenticated"}, status_code=401)
        return JSONResponse({"id": request.user.identity})

    return Starlette(
        routes=[
            Route("/read", handle, methods=["GET"]),
            Route("/mutate", handle, methods=["POST"]),
        ],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth),
                on_error=on_error,
            )
        ],
    )


def client_for(app: Any) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=APP_ORIGIN,
    )


def basic_header(email: str, password: str) -> dict[str, str]:
    encoded = base64.b64encode(f"{email}:{password}".encode()).decode()
    return {"authorization": f"Basic {encoded}"}


async def test_cross_origin_gateway_header_rejects_before_strategy_runs() -> (
    None
):
    async with init(OriginMember, OriginIdentifier, OriginToken, OriginSocial):
        seed_auth = Auth(
            user_model=OriginMember,
            identifier_model=OriginIdentifier,
            token_model=OriginToken,
            hasher=PasswordHasher(scrypt_n=2**12),
            identifiers=[Identifiers.email()],
            mfa=MFARealm.disabled(),
            social=SocialSettings(social_model=OriginSocial),
        )
        member = await seed_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )

        for make_app in (make_fastapi_app, make_starlette_app):
            gateway_strategy = CountingStrategy(member=member)
            client_strategy = CountingStrategy(member=member)
            auth = Auth(
                user_model=OriginMember,
                identifier_model=OriginIdentifier,
                token_model=OriginToken,
                hasher=PasswordHasher(scrypt_n=2**12),
                identifiers=[Identifiers.email()],
                mfa=MFARealm.disabled(),
                social=SocialSettings(social_model=OriginSocial),
                tokens=TokenSettings(
                    backends=[
                        Backend(
                            HeaderTransport("x-gateway-token"),
                            gateway_strategy,
                            credential_source="gateway",
                        ),
                        Backend(
                            HeaderTransport("x-api-key"),
                            client_strategy,
                            credential_source="client",
                        ),
                    ]
                ),
            )
            async with client_for(make_app(auth)) as client:
                for cross_headers in (
                    {"x-gateway-token": "gw-tok", "origin": EVIL_ORIGIN},
                    {
                        "x-gateway-token": "gw-tok",
                        "sec-fetch-site": "cross-site",
                    },
                ):
                    cross_site = await client.post(
                        "/mutate",
                        headers=cross_headers,
                    )
                    assert cross_site.status_code == 403
                    assert (
                        "does not come from your own page" in cross_site.text
                    )
                    assert gateway_strategy.calls == 0

                safe_get = await client.get(
                    "/read",
                    headers={
                        "x-gateway-token": "gw-tok",
                        "origin": EVIL_ORIGIN,
                    },
                )
                assert safe_get.status_code == 200
                assert gateway_strategy.calls == 1

                own_site = await client.post(
                    "/mutate",
                    headers={
                        "x-gateway-token": "gw-tok",
                        "origin": APP_ORIGIN,
                    },
                )
                assert own_site.status_code == 200
                assert gateway_strategy.calls == 2

                # Client-sent header is not ambient: cross-origin still runs.
                client_key = await client.post(
                    "/mutate",
                    headers={
                        "x-api-key": "api-tok",
                        "origin": EVIL_ORIGIN,
                    },
                )
                assert client_key.status_code == 200
                assert client_strategy.calls == 1


async def test_cross_origin_basic_post_rejects_before_throttle_and_password_check() -> (
    None
):
    async with init(OriginMember, OriginIdentifier, OriginToken, OriginSocial):
        for index, make_app in enumerate(
            (make_fastapi_app, make_starlette_app)
        ):
            email = f"basic-{index}@example.com"
            throttle = LoginThrottle(per_user=1, window=300.0)
            auth = Auth(
                user_model=OriginMember,
                identifier_model=OriginIdentifier,
                token_model=OriginToken,
                hasher=PasswordHasher(scrypt_n=2**12),
                identifiers=[Identifiers.email()],
                throttle=throttle,
                mfa=MFARealm.disabled(),
                social=SocialSettings(social_model=OriginSocial),
                tokens=TokenSettings(
                    backends=[Backend(BasicTransport(), BasicStrategy())]
                ),
            )
            await auth.register(
                identifiers={"email": email}, password=PASSWORD
            )

            async with client_for(make_app(auth)) as client:
                for cross_headers in (
                    {
                        **basic_header(email, "wrong-password-123"),
                        "origin": EVIL_ORIGIN,
                    },
                    {
                        **basic_header(email, "wrong-password-456"),
                        "sec-fetch-site": "cross-site",
                    },
                ):
                    cross_site_bad = await client.post(
                        "/mutate",
                        headers=cross_headers,
                    )
                    assert cross_site_bad.status_code == 403
                    assert (
                        "does not come from your own page"
                        in cross_site_bad.text
                    )

                # Throttle limit is 1: if BasicStrategy had run on the rejected
                # cross-origin request, this legitimate login would be 429.
                legitimate = await client.post(
                    "/mutate",
                    headers={
                        **basic_header(email, PASSWORD),
                        "origin": APP_ORIGIN,
                    },
                )
                assert legitimate.status_code == 200


async def test_cross_origin_gateway_external_jwt_does_not_fetch_jwks_create_user_or_fire_hook(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    clock = ProviderClock()
    token = idp.token(
        sub="ext-new-user",
        email="newcomer@example.com",
        email_verified=True,
    )

    for make_app in (make_fastapi_app, make_starlette_app):
        idp.calls = 0
        registered: list[OriginMember] = []

        def record_registered(
            user: OriginMember, bucket: list[OriginMember] = registered
        ) -> None:
            bucket.append(user)

        async with serve_idp(
            tmp_path,
            idp,
            clock,
            user=Create(EXTERNAL_PROVIDER, policy=LinkPolicy(create=True)),
        ) as (_url, _tr, _cache, strategy):
            auth = Auth(
                user_model=OriginMember,
                identifier_model=OriginIdentifier,
                token_model=OriginToken,
                hasher=PasswordHasher(scrypt_n=2**12),
                identifiers=[Identifiers.email()],
                mfa=MFARealm.disabled(),
                hooks=Hooks(on_registered=record_registered),
                social=SocialSettings(social_model=OriginSocial),
                tokens=TokenSettings(
                    backends=[
                        Backend(
                            HeaderTransport("x-gateway-jwt"),
                            strategy,
                            credential_source="gateway",
                        )
                    ]
                ),
            )
            async with (
                init(*auth.models),
                client_for(make_app(auth)) as client,
            ):
                for cross_headers in (
                    {"x-gateway-jwt": token, "origin": EVIL_ORIGIN},
                    {
                        "x-gateway-jwt": token,
                        "sec-fetch-site": "cross-site",
                    },
                ):
                    cross_site = await client.post(
                        "/mutate",
                        headers=cross_headers,
                    )
                    assert cross_site.status_code == 403
                    assert (
                        "does not come from your own page" in cross_site.text
                    )
                    assert idp.calls == 0
                    assert registered == []
                    assert await OriginMember.find_all().count() == 0
