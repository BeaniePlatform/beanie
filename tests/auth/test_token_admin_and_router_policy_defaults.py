"""API tokens are never administrators in beanie.auth, and password router defaults to policies=('web',)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Authority,
    Identifier,
    Identifiers,
    MFARealm,
    PasswordHasher,
    Token,
    User,
)
from beanie.auth._tokens import ACCESS, API, SESSION
from beanie.auth.fastapi import FastAPIAuth
from beanie.fastapi import add_beanie_error_handlers
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a strong password 123"


class Member(User):
    pass


class MemberIdentifier(Identifier):
    pass


class MemberToken(Token):
    pass


@pytest.fixture
async def auth_app() -> AsyncIterator[Auth[Member]]:
    auth: Auth[Member] = Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        mfa=MFARealm.disabled(),
    )
    async with init(
        *auth.models, skip_indexes=True, skip_search_indexes=True
    ):
        yield auth


async def test_api_bearer_token_of_administrator_is_never_administrator(
    auth_app: Auth[Member],
) -> None:
    boss = await auth_app.register(
        identifiers={"email": "boss@example.com"},
        password=PASSWORD,
        roles=[ADMINISTRATOR.name],
    )
    assert auth_app.is_administrator(boss) is True

    api_issued = await auth_app.login(boss, policy="api")
    api_principal = await auth_app.principal_for_token(
        api_issued.token, kinds=(API,)
    )
    assert api_principal is not None
    assert api_principal.limit is None
    assert api_principal.method == API
    assert auth_app.is_administrator(api_principal) is False
    assert auth_app.can(api_principal, Authority.ADMINISTER) is False

    mobile_issued = await auth_app.login(boss, policy="mobile")
    mobile_principal = await auth_app.principal_for_token(
        mobile_issued.token, kinds=(ACCESS,)
    )
    assert mobile_principal is not None
    assert mobile_principal.limit is None
    assert mobile_principal.method == ACCESS
    assert auth_app.is_administrator(mobile_principal) is False
    assert auth_app.can(mobile_principal, Authority.ADMINISTER) is False

    web_issued = await auth_app.login(boss, policy="web")
    web_principal = await auth_app.principal_for_token(
        web_issued.token, kinds=(SESSION,)
    )
    assert web_principal is not None
    assert web_principal.method == SESSION
    assert auth_app.is_administrator(web_principal) is True
    assert auth_app.can(web_principal, Authority.ADMINISTER) is True


def _assert_unknown_policy(response: httpx2.Response) -> None:
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["code"] == "unknown_policy"
    assert detail["message"] == "unknown policy"
    assert detail["hint"] == "Ask for one of the policies the server offers."


async def test_default_password_router_allows_only_web_policy_unless_opted_in(
    auth_app: Auth[Member],
) -> None:
    ann = await auth_app.register(
        identifiers={"email": "ann@example.com"},
        password=PASSWORD,
    )
    fa = FastAPIAuth(auth_app)
    default_app = FastAPI()
    add_beanie_error_handlers(default_app)
    default_app.include_router(fa.router(), prefix="/auth")

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=default_app),
        base_url="https://testserver",
    ) as client:
        api_resp = await client.post(
            "/auth/login?policy=api",
            json={"identifier": "ann@example.com", "password": PASSWORD},
        )
        _assert_unknown_policy(api_resp)
        assert await auth_app.tokens(ann) == []

        mobile_resp = await client.post(
            "/auth/login?policy=mobile",
            json={"identifier": "ann@example.com", "password": PASSWORD},
        )
        _assert_unknown_policy(mobile_resp)
        assert await auth_app.tokens(ann) == []

        web_resp = await client.post(
            "/auth/login",
            json={"identifier": "ann@example.com", "password": PASSWORD},
        )
        assert web_resp.status_code == 204
        assert auth_app.cookie_name in web_resp.cookies

    opt_in_app = FastAPI()
    add_beanie_error_handlers(opt_in_app)
    opt_in_app.include_router(
        fa.router(policies=("web", "api")),
        prefix="/auth",
    )

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=opt_in_app),
        base_url="https://testserver",
    ) as client:
        api_resp = await client.post(
            "/auth/login?policy=api",
            json={"identifier": "ann@example.com", "password": PASSWORD},
        )
        assert api_resp.status_code == 200
        body: dict[str, Any] = api_resp.json()
        assert body["token_type"] == "bearer"
        assert body["access_token"].startswith("bna_")

        mobile_resp = await client.post(
            "/auth/login?policy=mobile",
            json={"identifier": "ann@example.com", "password": PASSWORD},
        )
        _assert_unknown_policy(mobile_resp)
