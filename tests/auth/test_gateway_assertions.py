"""Corporate gateway signed JWT assertions (Cloudflare Access, Google IAP, Pomerium, oauth2-proxy) over real TLS."""

import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import httpx2
import pytest
from fastapi import Depends, FastAPI
from joserfc import jws
from joserfc.jwk import ECKey, RSAKey

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    Auth,
    Backend,
    BearerTransport,
    CookieTransport,
    HeaderTransport,
    Identifier,
    Identifiers,
    MFARealm,
    ProviderIdentity,
    RequestInfo,
    RightsSettings,
    Role,
    SocialAccount,
    SocialSettings,
    Token,
    TokenLimit,
    TokenSettings,
    User,
)
from beanie.auth.external import ExternalJWTStrategy, Lookup
from beanie.auth.fastapi import FastAPIAuth
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import Respond, answer, serve_routes
from tests.support.database import init

pytestmark = pytest.mark.feature

PROVIDER = "gateway"


class GatewayUser(User):
    pass


class GatewayIdentifier(Identifier):
    pass


class GatewayToken(Token):
    pass


class GatewaySocial(SocialAccount):
    pass


class Gateway:
    """A corporate gateway: a signing key served at a JWKS path and the assertions it signs."""

    def __init__(
        self,
        *,
        kind: str,
        kid: str,
        alg: str,
        typ: str,
        issuer: str,
        audience: Any,
        jwks_path: str,
        extra_claims: dict[str, Any] | None = None,
    ) -> None:
        self.kid = kid
        self.alg = alg
        self.typ = typ
        self.issuer = issuer
        self.audience = audience
        self.jwks_path = jwks_path
        self.extra = extra_claims or {}
        self.key: RSAKey | ECKey = (
            RSAKey.generate_key(2048, {"kid": kid})
            if kind == "rsa"
            else ECKey.generate_key("P-256", {"kid": kid})
        )

    def route(self, path: str) -> Respond:
        if path != self.jwks_path:
            return answer("404 Not Found", b"")
        body = json.dumps({"keys": [self.key.as_dict(private=False)]}).encode()
        return answer("200 OK", body, "Content-Type: application/jwk-set+json")

    def assertion(
        self,
        *,
        sub: str = "gw-user-1",
        key: Any = None,
        **changes: Any,
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": self.audience,
            "sub": sub,
            "email": "ann@example.com",
            "iat": now,
            "exp": now + 600,
            **self.extra,
            **changes,
        }
        claims = {k: v for k, v in claims.items() if v is not None}
        return jws.serialize_compact(
            {"alg": self.alg, "kid": self.kid, "typ": self.typ},
            json.dumps(claims).encode(),
            key or self.key,
            algorithms=[self.alg],
        )


def cloudflare() -> Gateway:
    team = "https://acme.cloudflareaccess.com"
    return Gateway(
        kind="rsa",
        kid="cf-key-1",
        alg="RS256",
        typ="JWT",
        issuer=team,
        audience=["a" * 64],
        jwks_path="/cdn-cgi/access/certs",
        extra_claims={
            "type": "app",
            "identity_nonce": "n1",
            "country": "PT",
            "nbf": int(time.time()) - 10,
        },
    )


def iap() -> Gateway:
    return Gateway(
        kind="ec",
        kid="iap-key-1",
        alg="ES256",
        typ="JWT",
        issuer="https://cloud.google.com/iap",
        audience="/projects/123456789/apps/my-project",
        jwks_path="/iap/verify/public_key-jwk",
        extra_claims={"hd": "example.com"},
    )


def pomerium() -> Gateway:
    return Gateway(
        kind="ec",
        kid="pomerium-key-1",
        alg="ES256",
        typ="JWT",
        issuer="app.example.com",
        audience="app.example.com",
        jwks_path="/.well-known/pomerium/jwks.json",
        extra_claims={"groups": ["staff", "admins"], "name": "Ann"},
    )


def oauth2_proxy_access_token() -> Gateway:
    return Gateway(
        kind="rsa",
        kid="okta-key-1",
        alg="RS256",
        typ="at+jwt",
        issuer="https://acme.okta.com/oauth2/default",
        audience="api://my-app",
        jwks_path="/oauth2/default/v1/keys",
        extra_claims={"scp": ["openid", "email"], "cid": "client-1"},
    )


def settings_for(gateway: Gateway, **more: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "issuer": gateway.issuer,
        "audience": (
            gateway.audience[0]
            if isinstance(gateway.audience, list)
            else gateway.audience
        ),
        "algorithms": (gateway.alg,),
        "typ": (gateway.typ,),
        "scopes": (Right.READ, Right.EDIT),
    }
    base.update(more)
    return base


def gateway_backend(transport: Any, strategy: ExternalJWTStrategy) -> Backend:
    if isinstance(transport, HeaderTransport):
        return Backend(transport, strategy, credential_source="gateway")
    return Backend(transport, strategy)


def build_auth(
    gateway: Gateway,
    jwks_url: str,
    http_transport: httpx2.AsyncHTTPTransport,
    cred_transport: Any,
    *,
    rights: RightsSettings | None = None,
    **more: Any,
) -> Auth[GatewayUser]:
    strategy = ExternalJWTStrategy.from_url(
        jwks_url,
        user=Lookup(PROVIDER),
        transport=http_transport,
        **settings_for(gateway, **more),
    )
    extra: dict[str, Any] = {"rights": rights} if rights is not None else {}
    extra.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=GatewayUser,
        identifier_model=GatewayIdentifier,
        token_model=GatewayToken,
        identifiers=[Identifiers.email()],
        social=SocialSettings(social_model=GatewaySocial),
        tokens=TokenSettings(
            backends=[gateway_backend(cred_transport, strategy)]
        ),
        **extra,
    )


def make_request(header: str, token: str | None) -> RequestInfo:
    return RequestInfo(headers={header: token} if token else {})


@asynccontextmanager
async def serve_gateway(
    tmp_path: Path, gateway: Gateway
) -> AsyncIterator[tuple[str, httpx2.AsyncHTTPTransport]]:
    async with serve_routes(tmp_path, gateway.route) as (base, http_transport):
        yield f"{base}{gateway.jwks_path}", http_transport


GATEWAY_CASES = {
    "cloudflare": (cloudflare, "Cf-Access-Jwt-Assertion"),
    "iap": (iap, "x-goog-iap-jwt-assertion"),
    "pomerium": (pomerium, "X-Pomerium-Jwt-Assertion"),
}


@pytest.fixture(params=list(GATEWAY_CASES))
async def setup(request: pytest.FixtureRequest, tmp_path: Path):
    build, header = GATEWAY_CASES[request.param]
    gateway = build()
    async with (
        init(GatewayUser, GatewayIdentifier, GatewayToken, GatewaySocial),
        serve_gateway(tmp_path, gateway) as (jwks_url, http_transport),
    ):
        auth = build_auth(
            gateway, jwks_url, http_transport, HeaderTransport(header)
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=None
        )
        await auth.link_account(
            user, ProviderIdentity(provider=PROVIDER, subject="gw-user-1")
        )
        yield gateway, auth, user, header, jwks_url, http_transport


# -- common gateway checks -------------------------------------------------


async def test_the_assertion_of_the_right_application_finds_the_user(
    setup: Any,
) -> None:
    gateway, auth, user, header, _url, _http = setup
    found = (
        await auth.identify(make_request(header, gateway.assertion()))
    ).principal
    assert found is not None
    assert found.user.id == user.id
    assert found.method == "external"


async def test_the_header_name_is_read_without_regard_to_case(
    setup: Any,
) -> None:
    gateway, auth, _user, header, _url, _http = setup
    found = (
        await auth.identify(
            make_request(header.swapcase(), gateway.assertion())
        )
    ).principal
    assert found is not None


async def test_a_request_with_no_assertion_is_nobody(setup: Any) -> None:
    _gateway, auth, _user, header, _url, _http = setup
    assert (await auth.identify(make_request(header, None))).principal is None


async def test_an_assertion_for_another_application_is_refused(
    setup: Any,
) -> None:
    gateway, auth, _user, header, _url, _http = setup
    other = "another-app" if isinstance(gateway.audience, str) else ["b" * 64]
    token = gateway.assertion(aud=other)
    assert (await auth.identify(make_request(header, token))).principal is None


async def test_an_assertion_of_another_account_of_the_gateway_is_refused(
    setup: Any,
) -> None:
    gateway, auth, _user, header, _url, _http = setup
    token = gateway.assertion(iss="https://other-team.example.net")
    assert (await auth.identify(make_request(header, token))).principal is None


async def test_an_assertion_signed_with_another_key_is_refused(
    setup: Any,
) -> None:
    gateway, auth, _user, header, _url, _http = setup
    other = (
        RSAKey.generate_key(2048, {"kid": gateway.kid})
        if gateway.alg == "RS256"
        else ECKey.generate_key("P-256", {"kid": gateway.kid})
    )
    token = gateway.assertion(key=other)
    assert (await auth.identify(make_request(header, token))).principal is None


async def test_an_expired_assertion_is_refused(setup: Any) -> None:
    gateway, auth, _user, header, _url, _http = setup
    now = int(time.time())
    token = gateway.assertion(iat=now - 7200, exp=now - 3600)
    assert (await auth.identify(make_request(header, token))).principal is None


async def test_a_person_the_app_does_not_know_is_nobody(setup: Any) -> None:
    gateway, auth, _user, header, _url, _http = setup
    token = gateway.assertion(sub="stranger")
    assert (await auth.identify(make_request(header, token))).principal is None


async def test_a_disabled_person_is_refused_with_a_good_assertion(
    setup: Any,
) -> None:
    gateway, auth, user, header, _url, _http = setup
    await user.set({GatewayUser.is_active: False})
    assert (
        await auth.identify(make_request(header, gateway.assertion()))
    ).principal is None


async def test_the_default_typ_of_an_access_token_does_not_fit_a_gateway(
    setup: Any,
) -> None:
    gateway, _auth, _user, header, jwks_url, http_transport = setup
    strategy_only = build_auth(
        gateway,
        jwks_url,
        http_transport,
        HeaderTransport(header),
        typ=("at+jwt",),
    )
    assert (
        await strategy_only.identify(make_request(header, gateway.assertion()))
    ).principal is None


async def test_without_scopes_in_the_setting_an_assertion_gives_no_rights(
    setup: Any,
) -> None:
    gateway, _auth, _user, header, jwks_url, http_transport = setup
    auth = build_auth(
        gateway, jwks_url, http_transport, HeaderTransport(header), scopes=None
    )
    user = await auth.register(
        identifiers={"email": "bob@example.com"}, password=None
    )
    await auth.link_account(
        user, ProviderIdentity(provider=PROVIDER, subject="gw-user-2")
    )
    found = (
        await auth.identify(
            make_request(header, gateway.assertion(sub="gw-user-2"))
        )
    ).principal
    assert found is not None
    assert found.limit == TokenLimit(mode=Mode.FULL, rights=set())


# -- Cloudflare cookie and service token -----------------------------------


async def test_cloudflare_also_puts_the_assertion_in_a_cookie(
    tmp_path: Path,
) -> None:
    gateway = cloudflare()
    async with (
        init(GatewayUser, GatewayIdentifier, GatewayToken, GatewaySocial),
        serve_gateway(tmp_path, gateway) as (jwks_url, http_transport),
    ):
        auth = build_auth(
            gateway,
            jwks_url,
            http_transport,
            CookieTransport("CF_Authorization"),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=None
        )
        await auth.link_account(
            user, ProviderIdentity(provider=PROVIDER, subject="gw-user-1")
        )
        info = RequestInfo(cookies={"CF_Authorization": gateway.assertion()})
        found = (await auth.identify(info)).principal
        assert found is not None
        assert found.user.id == user.id


async def test_a_service_token_without_a_subject_is_refused(
    tmp_path: Path,
) -> None:
    gateway = cloudflare()
    async with (
        init(GatewayUser, GatewayIdentifier, GatewayToken, GatewaySocial),
        serve_gateway(tmp_path, gateway) as (jwks_url, http_transport),
    ):
        auth = build_auth(
            gateway,
            jwks_url,
            http_transport,
            HeaderTransport("Cf-Access-Jwt-Assertion"),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=None
        )
        await auth.link_account(
            user, ProviderIdentity(provider=PROVIDER, subject="gw-user-1")
        )
        token = gateway.assertion(sub="", common_name="my-service.access")
        assert (
            await auth.identify(make_request("Cf-Access-Jwt-Assertion", token))
        ).principal is None


# -- oauth2-proxy ----------------------------------------------------------


async def test_oauth2_proxy_forwards_an_access_token_that_is_checked_as_one(
    tmp_path: Path,
) -> None:
    gateway = oauth2_proxy_access_token()
    async with (
        init(GatewayUser, GatewayIdentifier, GatewayToken, GatewaySocial),
        serve_gateway(tmp_path, gateway) as (jwks_url, http_transport),
    ):
        auth = build_auth(
            gateway,
            jwks_url,
            http_transport,
            HeaderTransport("X-Forwarded-Access-Token"),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=None
        )
        await auth.link_account(
            user, ProviderIdentity(provider=PROVIDER, subject="gw-user-1")
        )
        found = (
            await auth.identify(
                make_request("X-Forwarded-Access-Token", gateway.assertion())
            )
        ).principal
        assert found is not None
        assert found.limit == TokenLimit(mode=Mode.FULL, rights=set())


async def test_oauth2_proxy_with_the_authorization_header_uses_a_bearer_backend(
    tmp_path: Path,
) -> None:
    gateway = oauth2_proxy_access_token()
    async with (
        init(GatewayUser, GatewayIdentifier, GatewayToken, GatewaySocial),
        serve_gateway(tmp_path, gateway) as (jwks_url, http_transport),
    ):
        auth = build_auth(gateway, jwks_url, http_transport, BearerTransport())
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=None
        )
        await auth.link_account(
            user, ProviderIdentity(provider=PROVIDER, subject="gw-user-1")
        )
        info = RequestInfo(
            headers={"authorization": f"Bearer {gateway.assertion()}"}
        )
        assert (await auth.identify(info)).principal is not None


async def test_the_id_token_that_oauth2_proxy_can_forward_is_not_an_access_token(
    tmp_path: Path,
) -> None:
    gateway = oauth2_proxy_access_token()
    async with (
        init(GatewayUser, GatewayIdentifier, GatewayToken, GatewaySocial),
        serve_gateway(tmp_path, gateway) as (jwks_url, http_transport),
    ):
        auth = build_auth(gateway, jwks_url, http_transport, BearerTransport())
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=None
        )
        await auth.link_account(
            user, ProviderIdentity(provider=PROVIDER, subject="gw-user-1")
        )
        token = gateway.assertion(
            nonce="n-0S6_WzA2Mj", at_hash="77QmUPtjPfzWtF2AnpK9RQ"
        )
        info = RequestInfo(headers={"authorization": f"Bearer {token}"})
        assert (await auth.identify(info)).principal is None


# -- Cloudflare cookie vs header CSRF in FastAPI ---------------------------


def make_posts_app(auth: Auth[GatewayUser]) -> FastAPI:
    fa = FastAPIAuth(auth)
    current_user = fa.current_user()
    can_edit = fa.require(Right.EDIT)
    app = FastAPI()
    add_beanie_error_handlers(app)

    @app.get("/posts")
    async def read_posts(
        user: Annotated[GatewayUser, Depends(current_user)],
    ) -> list[Any]:
        return []

    @app.post("/posts")
    async def make_post(
        user: Annotated[GatewayUser, Depends(can_edit)],
    ) -> dict[str, bool]:
        return {"ok": True}

    return app


async def test_a_change_with_only_the_cloudflare_cookie_needs_the_csrf_header(
    tmp_path: Path,
) -> None:
    gateway = cloudflare()
    async with (
        init(GatewayUser, GatewayIdentifier, GatewayToken, GatewaySocial),
        serve_gateway(tmp_path, gateway) as (jwks_url, http_transport),
    ):
        auth = build_auth(
            gateway,
            jwks_url,
            http_transport,
            CookieTransport("CF_Authorization"),
            rights=RightsSettings(
                roles=[Role(name="editor", rights={Right.READ, Right.EDIT})]
            ),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=None,
            roles=["editor"],
        )
        await auth.link_account(
            user, ProviderIdentity(provider=PROVIDER, subject="gw-user-1")
        )
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=make_posts_app(auth)),
            base_url="https://test",
        ) as client:
            client.cookies.set("CF_Authorization", gateway.assertion())
            reading = await client.get("/posts")
            changing = await client.post("/posts")
        assert reading.status_code == 200
        assert changing.status_code == 403
        detail = changing.json()["detail"]
        assert detail["code"] == "csrf"
        assert detail["message"]
        assert detail["hint"]


async def test_a_change_with_the_cloudflare_header_needs_no_csrf_header(
    tmp_path: Path,
) -> None:
    gateway = cloudflare()
    async with (
        init(GatewayUser, GatewayIdentifier, GatewayToken, GatewaySocial),
        serve_gateway(tmp_path, gateway) as (jwks_url, http_transport),
    ):
        auth = build_auth(
            gateway,
            jwks_url,
            http_transport,
            HeaderTransport("Cf-Access-Jwt-Assertion"),
            rights=RightsSettings(
                roles=[Role(name="editor", rights={Right.READ, Right.EDIT})]
            ),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=None,
            roles=["editor"],
        )
        await auth.link_account(
            user, ProviderIdentity(provider=PROVIDER, subject="gw-user-1")
        )
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=make_posts_app(auth)),
            base_url="https://test",
        ) as client:
            reply = await client.post(
                "/posts",
                headers={"Cf-Access-Jwt-Assertion": gateway.assertion()},
            )
        assert reply.status_code == 200
