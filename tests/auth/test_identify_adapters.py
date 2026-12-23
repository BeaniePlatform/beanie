"""FastAPI and Starlette adapter handling of IdentifyReason and refused credential chains."""

import base64
from dataclasses import dataclass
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
    Credential,
    HeaderTransport,
    Identified,
    Identifier,
    Identifiers,
    IdentifyReason,
    Issued,
    LoginThrottle,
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
from beanie.auth.csrf import csrf_token
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.starlette import StarletteBackend, on_error, requires
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import DEFAULT_START
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
BAD_TOKEN = "bna_" + "x" * 40
BEARER_HEADERS = {"authorization": "Bearer abc"}


class AdapterMember(User):
    pass


class AdapterIdentifier(Identifier):
    pass


class AdapterToken(Token):
    pass


def basic_value(password: str) -> str:
    encoded = base64.b64encode(f"ann@example.com:{password}".encode()).decode()
    return f"Basic {encoded}"


REFUSED_HEADERS = {
    "bearer": {"authorization": f"Bearer {BAD_TOKEN}"},
    "api-key": {"x-api-key": BAD_TOKEN},
    "basic": {"authorization": basic_value("not the password at all")},
}


@dataclass(frozen=True, slots=True)
class FixedReasonStrategy:
    answer: IdentifyReason
    wait: float | None = None

    async def identify(
        self, auth: Any, credential: Credential, request: RequestInfo
    ) -> Identified:
        return Identified(None, self.answer, credential, self.wait)


def make_auth(
    backends: list[Backend], *, throttle: LoginThrottle | None = None
) -> Auth[AdapterMember]:
    return Auth(
        user_model=AdapterMember,
        identifier_model=AdapterIdentifier,
        token_model=AdapterToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=lambda: DEFAULT_START,
        throttle=throttle,
        tokens=TokenSettings(
            policies={"web": Session(), "api": Bearer()}, backends=backends
        ),
        rights=RightsSettings(
            roles=[Role(name="editor", rights={Right.READ, Right.EDIT})]
        ),
        mfa=MFARealm.disabled(),
    )


def full_chain() -> list[Backend]:
    return [
        Backend(CookieTransport("sid"), SessionStrategy()),
        Backend(BearerTransport(), TokenStrategy()),
        Backend(
            HeaderTransport("x-api-key"),
            TokenStrategy(),
            credential_source="client",
        ),
        Backend(BasicTransport(), BasicStrategy()),
    ]


def fastapi_app(auth: Auth[AdapterMember]) -> FastAPI:
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)

    @app.get("/me")
    async def me(
        user: Annotated[AdapterMember, Depends(fa.current_user())],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    @app.get("/maybe")
    async def maybe(
        user: Annotated[
            AdapterMember | None, Depends(fa.current_user(optional=True))
        ],
    ) -> dict[str, bool]:
        return {"anonymous": user is None}

    return app


def starlette_app(auth: Auth[AdapterMember]) -> Starlette:
    @requires(Right.READ)
    def guarded(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True})

    def public(request: Request) -> JSONResponse:
        return JSONResponse({"authenticated": request.user.is_authenticated})

    app = Starlette(
        routes=[Route("/guarded", guarded), Route("/public", public)],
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


def fastapi_logout_app(auth: Auth[AdapterMember]) -> FastAPI:
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(FastAPIAuth(auth).router(), prefix="/auth")
    return app


def starlette_logout_app(auth: Auth[AdapterMember]) -> Starlette:
    async def logout(request: Request) -> JSONResponse:
        await auth.logout(request.cookies["sid"])
        reply = JSONResponse({"ended": True})
        reply.delete_cookie("sid")
        return reply

    return Starlette(
        routes=[Route("/logout", logout, methods=["POST"])],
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
        transport=httpx2.ASGITransport(app=app), base_url="https://test"
    )


@pytest.fixture
async def ann_ctx():
    auth = make_auth(full_chain())
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["editor"],
        )
        yield auth, user


@pytest.mark.parametrize("kind", list(REFUSED_HEADERS))
async def test_refused_credential_vetoes_good_cookie_on_both_adapters(
    ann_ctx: Any, kind: str
) -> None:
    auth, user = ann_ctx
    session = await auth.login(user, policy="web")
    assert isinstance(session, Issued)

    async with client_for(fastapi_app(auth)) as client:
        client.cookies.set("sid", session.token)
        for path in ("/me", "/maybe"):
            reply = await client.get(path, headers=REFUSED_HEADERS[kind])
            assert reply.status_code == 401
            assert "www-authenticate" in reply.headers
            if kind == "bearer":
                assert (
                    reply.headers["www-authenticate"]
                    == 'Bearer error="invalid_token"'
                )

    async with client_for(starlette_app(auth)) as client:
        client.cookies.set("sid", session.token)
        for path in ("/guarded", "/public"):
            reply = await client.get(path, headers=REFUSED_HEADERS[kind])
            assert reply.status_code == 401
            assert "www-authenticate" in reply.headers


async def test_missing_credential_and_good_cookie_alone(ann_ctx: Any) -> None:
    auth, user = ann_ctx
    session = await auth.login(user, policy="web")
    assert isinstance(session, Issued)

    async with client_for(fastapi_app(auth)) as client:
        assert (await client.get("/maybe")).json() == {"anonymous": True}
        unauth = await client.get("/me")
        assert unauth.status_code == 401
        assert unauth.headers["www-authenticate"] == "Bearer"
        client.cookies.set("sid", session.token)
        assert (await client.get("/me")).status_code == 200

    async with client_for(starlette_app(auth)) as client:
        assert (await client.get("/public")).json() == {"authenticated": False}


@pytest.mark.parametrize(
    "reason, wait, status, challenge",
    [
        (IdentifyReason.INVALID, None, 401, 'Bearer error="invalid_token"'),
        (IdentifyReason.EXPIRED, None, 401, 'Bearer error="invalid_token"'),
        (IdentifyReason.SECOND_FACTOR, None, 401, "Bearer"),
        (IdentifyReason.THROTTLED, 7.2, 429, None),
        (IdentifyReason.UNAVAILABLE, None, 503, None),
    ],
)
async def test_adapters_map_every_identify_reason_to_status_and_headers(
    reason: IdentifyReason,
    wait: float | None,
    status: int,
    challenge: str | None,
) -> None:
    auth = make_auth(
        [Backend(BearerTransport(), FixedReasonStrategy(reason, wait))]
    )
    async with client_for(fastapi_app(auth)) as client:
        for path in ("/me", "/maybe"):
            reply = await client.get(path, headers=BEARER_HEADERS)
            assert reply.status_code == status
            if status == 429:
                assert reply.headers["retry-after"] == "8"
            if challenge is not None:
                assert reply.headers["www-authenticate"] == challenge

    async with client_for(starlette_app(auth)) as client:
        for path in ("/guarded", "/public"):
            reply = await client.get(path, headers=BEARER_HEADERS)
            assert reply.status_code == status
            if status == 429:
                assert reply.headers["retry-after"] == "8"
            if challenge is not None:
                assert reply.headers["www-authenticate"] == challenge


@pytest.mark.parametrize("make_app", [fastapi_app, starlette_app])
async def test_basic_throttle_returns_429_without_leaking_password(
    make_app: Any,
) -> None:
    auth = make_auth(
        [Backend(BasicTransport(), BasicStrategy())],
        throttle=LoginThrottle(per_user=2, window=60, clock=lambda: 0.0),
    )
    async with init(*auth.models):
        await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        path = "/me" if make_app is fastapi_app else "/guarded"
        headers = {"authorization": basic_value("wrong one")}
        async with client_for(make_app(auth)) as client:
            statuses = [
                (await client.get(path, headers=headers)).status_code
                for _ in range(4)
            ]
            last = await client.get(path, headers=headers)
        assert statuses == [401, 401, 429, 429]
        assert int(last.headers["retry-after"]) >= 1
        assert "wrong one" not in last.text


async def test_request_read_once_and_custom_bearer_transport_in_openapi() -> (
    None
):
    class CountingTransport:
        scheme = "bearer"

        def __init__(self) -> None:
            self.reads = 0
            self.inner = BearerTransport()

        def extract(self, request: RequestInfo) -> Credential | None:
            self.reads += 1
            return self.inner.extract(request)

    for make_app, path in (
        (fastapi_app, "/me"),
        (starlette_app, "/guarded"),
    ):
        counting = CountingTransport()
        auth = make_auth([Backend(counting, TokenStrategy())])
        async with init(*auth.models):
            async with client_for(make_app(auth)) as client:
                reply = await client.get(
                    path, headers={"authorization": f"Bearer {BAD_TOKEN}"}
                )
            assert reply.status_code == 401
            assert (
                reply.headers["www-authenticate"]
                == 'Bearer error="invalid_token"'
            )
            assert counting.reads == 1

    schema_auth = make_auth([Backend(CountingTransport(), TokenStrategy())])
    async with client_for(fastapi_app(schema_auth)) as client:
        schema = (await client.get("/openapi.json")).json()
    kinds = {
        (entry.get("type"), entry.get("scheme"))
        for entry in schema["components"]["securitySchemes"].values()
    }
    assert ("http", "bearer") in kinds


@pytest.mark.parametrize("kind", list(REFUSED_HEADERS))
@pytest.mark.parametrize(
    "path, make_app, ok_status",
    [
        ("/auth/logout", fastapi_logout_app, 204),
        ("/logout", starlette_logout_app, 200),
    ],
)
async def test_logout_refused_credential_keeps_cookie_and_session(
    ann_ctx: Any, kind: str, path: str, make_app: Any, ok_status: int
) -> None:
    auth, user = ann_ctx
    session = await auth.login(user, policy="web")
    assert isinstance(session, Issued)
    async with client_for(make_app(auth)) as client:
        client.cookies.set("sid", session.token)
        client.cookies.set("beanie_session", session.token)
        refused = await client.post(
            path,
            headers={
                **REFUSED_HEADERS[kind],
                "x-csrf-token": csrf_token(session.token),
            },
        )
        assert refused.status_code == 401
        assert refused.headers.get_list("set-cookie") == []
        assert await auth.lookup(session.token) is not None

        # Good cookie alone ends session and clears cookie
        ok = await client.post(
            path, headers={"x-csrf-token": csrf_token(session.token)}
        )
        assert ok.status_code == ok_status
        assert await auth.lookup(session.token) is None
        assert any(
            c.startswith(("sid=", "beanie_session="))
            for c in ok.headers.get_list("set-cookie")
        )


async def test_logout_throttled_and_unavailable_keep_cookie() -> None:
    # Throttled Basic -> 429
    throttled_auth = make_auth(
        [
            Backend(CookieTransport("sid"), SessionStrategy()),
            Backend(BasicTransport(), BasicStrategy()),
        ],
        throttle=LoginThrottle(per_user=2, window=60, clock=lambda: 0.0),
    )
    async with init(*throttled_auth.models):
        user = await throttled_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        session = await throttled_auth.login(user, policy="web")
        assert isinstance(session, Issued)
        headers = {
            "authorization": basic_value("wrong"),
            "x-csrf-token": csrf_token(session.token),
        }
        async with client_for(fastapi_logout_app(throttled_auth)) as client:
            client.cookies.set("sid", session.token)
            client.cookies.set("beanie_session", session.token)
            first = [
                (
                    await client.post("/auth/logout", headers=headers)
                ).status_code
                for _ in range(2)
            ]
            reply = await client.post("/auth/logout", headers=headers)
        assert first == [401, 401]
        assert reply.status_code == 429
        assert int(reply.headers["retry-after"]) >= 1
        assert reply.headers.get_list("set-cookie") == []
        assert await throttled_auth.lookup(session.token) is not None

    # Unavailable header key -> 503
    down_auth = make_auth(
        [
            Backend(CookieTransport("sid"), SessionStrategy()),
            Backend(
                HeaderTransport("x-api-key"),
                FixedReasonStrategy(IdentifyReason.UNAVAILABLE),
                credential_source="client",
            ),
        ]
    )
    async with init(*down_auth.models):
        user = await down_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        session = await down_auth.login(user, policy="web")
        assert isinstance(session, Issued)
        async with client_for(fastapi_logout_app(down_auth)) as client:
            client.cookies.set("sid", session.token)
            client.cookies.set("beanie_session", session.token)
            reply = await client.post(
                "/auth/logout",
                headers={
                    "x-api-key": "abc",
                    "x-csrf-token": csrf_token(session.token),
                },
            )
        assert reply.status_code == 503
        assert reply.headers.get_list("set-cookie") == []
        assert await down_auth.lookup(session.token) is not None


async def test_stale_cookie_does_not_veto_good_bearer_or_logout(
    ann_ctx: Any,
) -> None:
    auth, user = ann_ctx
    api_tok = await auth.login(user, policy="api")
    assert isinstance(api_tok, Issued)

    for make_app, path in (
        (fastapi_app, "/me"),
        (starlette_app, "/guarded"),
    ):
        async with client_for(make_app(auth)) as client:
            client.cookies.set("sid", "a session that ended")
            ok = await client.get(
                path, headers={"authorization": f"Bearer {api_tok.token}"}
            )
            assert ok.status_code == 200
            alone = await client.get(path)
            assert alone.status_code == 401

    async with client_for(fastapi_logout_app(auth)) as client:
        client.cookies.set("sid", "a session that ended")
        cleared = await client.post("/auth/logout")
        assert cleared.status_code == 204
        assert any(
            c.startswith(("sid=", "beanie_session="))
            for c in cleared.headers.get_list("set-cookie")
        )
        vetoed = await client.post(
            "/auth/logout", headers=REFUSED_HEADERS["api-key"]
        )
        assert vetoed.status_code == 401
        assert vetoed.headers.get_list("set-cookie") == []
