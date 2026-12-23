"""A 401 distinguishes a missing bearer token from an invalid one (RFC 6750 / RFC 9068)."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

import httpx2
import pytest
from fastapi import Depends, FastAPI
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route

from beanie._rights import Right
from beanie.auth import (
    Auth,
    Backend,
    Bearer,
    BearerTransport,
    CookieTransport,
    Identifier,
    Identifiers,
    Issued,
    MFARealm,
    PasswordHasher,
    Session,
    SessionStrategy,
    Token,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.starlette import StarletteBackend, on_error, requires
from beanie.fastapi import add_beanie_error_handlers
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
INVALID = 'Bearer error="invalid_token"'
START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


def make_auth(clock: Clock, backends: list[Backend]) -> Auth:
    return Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.username()],
        clock=clock,
        tokens=TokenSettings(
            policies={"key": Bearer(ttl=timedelta(hours=1)), "web": Session()},
            backends=backends,
        ),
        mfa=MFARealm.disabled(),
    )


def bearer_backends() -> list[Backend]:
    return [Backend(BearerTransport(), TokenStrategy())]


def fastapi_app(auth: Auth) -> FastAPI:
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)

    @app.get("/me")
    async def me(user: Annotated[Account, Depends(fa.current_user())]):
        return {"ok": True}

    @app.get("/maybe")
    async def maybe(
        user: Annotated[
            Account | None, Depends(fa.current_user(optional=True))
        ],
    ):
        return {"anonymous": user is None}

    @app.post("/edit")
    async def edit(user: Annotated[Account, Depends(fa.require(Right.EDIT))]):
        return {"ok": True}

    return app


def starlette_app(auth: Auth) -> Starlette:
    @requires("post:edit")
    def edit(request):
        return JSONResponse({"ok": True})

    app = Starlette(
        routes=[Route("/edit", edit, methods=["GET", "POST"])],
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


def client_for(app) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://test"
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(params=["fastapi", "starlette"])
def target(request):
    if request.param == "fastapi":
        return fastapi_app, "/me"
    return starlette_app, "/edit"


async def issue(auth: Auth) -> tuple[Account, Issued]:
    ann = await auth.register(
        identifiers={"username": "ann"}, password=PASSWORD, roles=[]
    )
    issued = await auth.login(ann, policy="key")
    assert isinstance(issued, Issued)
    return ann, issued


async def test_no_token_gets_the_scheme_only(clock: Clock, target) -> None:
    make_app, path = target
    auth = make_auth(clock, bearer_backends())
    async with init(*auth.models), client_for(make_app(auth)) as client:
        response = await client.get(path)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "token",
    ["not-a-token", "bns_" + "a" * 30, "x" * 500],
)
async def test_a_token_that_is_not_valid_gets_invalid_token(
    clock: Clock, target, token: str
) -> None:
    make_app, path = target
    auth = make_auth(clock, bearer_backends())
    async with init(*auth.models), client_for(make_app(auth)) as client:
        response = await client.get(
            path, headers={"Authorization": f"Bearer {token}"}
        )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == INVALID
    assert token not in response.headers["www-authenticate"]
    assert token not in response.text
    assert "error_description" not in response.headers["www-authenticate"]


async def test_an_expired_token_gets_invalid_token(
    clock: Clock, target
) -> None:
    make_app, path = target
    auth = make_auth(clock, bearer_backends())
    async with init(*auth.models):
        _, issued = await issue(auth)
        clock.now += timedelta(hours=2)
        async with client_for(make_app(auth)) as client:
            response = await client.get(
                path, headers={"Authorization": f"Bearer {issued.token}"}
            )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == INVALID


async def test_a_revoked_token_gets_invalid_token(
    clock: Clock, target
) -> None:
    make_app, path = target
    auth = make_auth(clock, bearer_backends())
    async with init(*auth.models):
        ann, issued = await issue(auth)
        await auth.revoke_all(ann)
        async with client_for(make_app(auth)) as client:
            response = await client.get(
                path, headers={"Authorization": f"Bearer {issued.token}"}
            )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == INVALID


async def test_another_scheme_in_the_authorization_header_is_no_token(
    clock: Clock, target
) -> None:
    make_app, path = target
    auth = make_auth(clock, bearer_backends())
    async with init(*auth.models), client_for(make_app(auth)) as client:
        response = await client.get(
            path, headers={"Authorization": "Basic dXNlcjpwYXNz"}
        )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_a_good_token_is_no_401(clock: Clock) -> None:
    auth = make_auth(clock, bearer_backends())
    async with init(*auth.models):
        _, issued = await issue(auth)
        async with client_for(fastapi_app(auth)) as client:
            response = await client.get(
                "/me", headers={"Authorization": f"Bearer {issued.token}"}
            )
    assert response.status_code == 200


async def test_a_session_cookie_that_is_not_valid_has_no_error_code(
    clock: Clock,
) -> None:
    auth = make_auth(
        clock, [Backend(CookieTransport("sid"), SessionStrategy())]
    )
    async with init(*auth.models), client_for(fastapi_app(auth)) as client:
        client.cookies.set("sid", "bns_" + "a" * 30)
        response = await client.get("/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Session"


async def test_a_cookie_next_to_a_bearer_backend_is_no_bearer_token(
    clock: Clock,
) -> None:
    auth = make_auth(
        clock,
        [
            Backend(BearerTransport(), TokenStrategy()),
            Backend(CookieTransport("sid"), SessionStrategy()),
        ],
    )
    async with init(*auth.models), client_for(fastapi_app(auth)) as client:
        client.cookies.set("sid", "bns_" + "a" * 30)
        response = await client.get("/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_the_optional_dependency_answers_401_for_a_token_that_was_sent(
    clock: Clock,
) -> None:
    auth = make_auth(clock, bearer_backends())
    async with init(*auth.models), client_for(fastapi_app(auth)) as client:
        response = await client.get(
            "/maybe", headers={"Authorization": "Bearer junk"}
        )
        missing = await client.get("/maybe")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == INVALID
    assert missing.status_code == 200
    assert missing.json() == {"anonymous": True}


async def test_a_wrong_person_is_403_with_no_challenge(clock: Clock) -> None:
    auth = make_auth(clock, bearer_backends())
    async with init(*auth.models):
        _, issued = await issue(auth)
        async with client_for(fastapi_app(auth)) as client:
            response = await client.post(
                "/edit", headers={"Authorization": f"Bearer {issued.token}"}
            )
    assert response.status_code == 403
    assert "www-authenticate" not in response.headers


def test_the_fastapi_401_without_a_request_keeps_the_plain_scheme(
    clock: Clock,
) -> None:
    fa = FastAPIAuth(make_auth(clock, bearer_backends()))
    assert fa.unauthorized().response_headers() == {
        "WWW-Authenticate": "Bearer"
    }
