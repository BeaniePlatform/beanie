"""JWKS route publishing public keys for FastAPI and Starlette."""

from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from starlette.applications import Starlette

from beanie.auth import (
    Auth,
    Identifiers,
    JWTConfig,
    MFARealm,
    TokenSettings,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.keys import KeyRing, SigningKey
from beanie.auth.starlette.jwks import jwks_route
from beanie.exceptions import JWTSetupError

pytestmark = pytest.mark.feature

PRIVATE_MEMBERS = {"d", "p", "q", "dp", "dq", "qi"}


class JwksMember(User):
    pass


def make_auth(*keys: SigningKey) -> Auth[JwksMember]:
    return Auth(
        user_model=JwksMember,
        identifiers=[Identifiers.email()],
        tokens=TokenSettings(
            jwt=JWTConfig(
                keys=KeyRing(*keys),
                issuer="https://api.example.com",
                audience="api",
            )
        ),
        mfa=MFARealm.disabled(),
    )


def client_for(app: Any) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="https://api.example.com",
    )


def fastapi_app(auth: Auth[JwksMember], **options: Any) -> FastAPI:
    app = FastAPI()
    app.include_router(FastAPIAuth(auth).jwks_router(**options))
    return app


def starlette_app(auth: Auth[JwksMember], **options: Any) -> Starlette:
    return Starlette(routes=[jwks_route(auth, **options)])


APPS: list[Callable[..., Any]] = [fastapi_app, starlette_app]


@pytest.mark.parametrize("make_app", APPS)
async def test_jwks_document_lists_public_keys_only(
    make_app: Callable[..., Any],
) -> None:
    first = SigningKey.generate("ES256", kid="first")
    second = SigningKey.generate("Ed25519", kid="second")
    async with client_for(make_app(make_auth(first, second))) as client:
        response = await client.get("/.well-known/jwks.json")
    assert response.status_code == 200
    body = response.json()
    assert [entry["kid"] for entry in body["keys"]] == ["first", "second"]
    for jwk in body["keys"]:
        assert not PRIVATE_MEMBERS & set(jwk)
        assert jwk["use"] == "sig"


@pytest.mark.parametrize("make_app", APPS)
async def test_jwks_response_headers(make_app: Callable[..., Any]) -> None:
    auth = make_auth(SigningKey.generate(kid="k-active"))
    async with client_for(make_app(auth)) as client:
        response = await client.get("/.well-known/jwks.json")
    assert response.headers["content-type"].startswith(
        "application/jwk-set+json"
    )
    assert response.headers["cache-control"] == "public, max-age=300"
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("make_app", APPS)
async def test_jwks_path_and_cache_time_are_configurable(
    make_app: Callable[..., Any],
) -> None:
    auth = make_auth(SigningKey.generate(kid="k-active"))
    app = make_app(auth, path="/keys", max_age=60)
    async with client_for(app) as client:
        moved = await client.get("/keys")
        old = await client.get("/.well-known/jwks.json")
    assert moved.status_code == 200
    assert moved.headers["cache-control"] == "public, max-age=60"
    assert old.status_code == 404


@pytest.mark.parametrize("make_app", APPS)
async def test_jwks_route_allows_get_only(
    make_app: Callable[..., Any],
) -> None:
    auth = make_auth(SigningKey.generate(kid="k-active"))
    async with client_for(make_app(auth)) as client:
        response = await client.post("/.well-known/jwks.json")
    assert response.status_code == 405


@pytest.mark.parametrize("make_app", APPS)
def test_jwks_route_refuses_negative_max_age(
    make_app: Callable[..., Any],
) -> None:
    auth = make_auth(SigningKey.generate(kid="k-active"))
    with pytest.raises(JWTSetupError, match="max_age") as caught:
        make_app(auth, max_age=-1)
    assert "0 or more" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "max_age" in caught.value.beanie_hint


@pytest.mark.parametrize("make_app", APPS)
def test_jwks_route_requires_asymmetric_keys(
    make_app: Callable[..., Any],
) -> None:
    symmetric = Auth(
        user_model=JwksMember,
        identifiers=[Identifiers.email()],
        tokens=TokenSettings(
            jwt=JWTConfig(
                secret="a-secret-of-at-least-thirty-two-bytes!",
                issuer="https://api.example.com",
                audience="api",
            )
        ),
        mfa=MFARealm.disabled(),
    )
    with pytest.raises(JWTSetupError, match="keys") as sym_err:
        make_app(symmetric)
    assert "no JWKS to publish" in str(sym_err.value)
    assert "TokenSettings(jwt=JWTConfig(" in str(sym_err.value)
    assert "Auth(jwt=" not in str(sym_err.value)
    assert sym_err.value.beanie_hint is not None
    assert "TokenSettings(jwt=JWTConfig(" in sym_err.value.beanie_hint

    no_jwt = Auth(
        user_model=JwksMember,
        identifiers=[Identifiers.email()],
        mfa=MFARealm.disabled(),
    )
    with pytest.raises(JWTSetupError, match="keys") as no_jwt_err:
        make_app(no_jwt)
    assert "no JWKS to publish" in str(no_jwt_err.value)
    assert "TokenSettings(jwt=JWTConfig(" in str(no_jwt_err.value)
    assert "Auth(jwt=" not in str(no_jwt_err.value)
    assert no_jwt_err.value.beanie_hint is not None
    assert "TokenSettings(jwt=JWTConfig(" in no_jwt_err.value.beanie_hint


@pytest.mark.parametrize("make_app", APPS)
async def test_jwks_rotation_publishes_active_and_retired_keys(
    make_app: Callable[..., Any],
) -> None:
    active = SigningKey.generate(kid="new")
    previous = SigningKey.generate(kid="old")
    retired = SigningKey.from_pem(previous.to_pem(), kid="old", sign=False)
    async with client_for(make_app(make_auth(active, retired))) as client:
        body = (await client.get("/.well-known/jwks.json")).json()
    assert [entry["kid"] for entry in body["keys"]] == ["new", "old"]
