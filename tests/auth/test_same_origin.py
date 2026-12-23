"""Same-origin protection for gateway headers, HTTP Basic, API keys, and WebSockets."""

import base64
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
from joserfc.jwk import RSAKey
from pydantic import ValidationError
from starlette.requests import HTTPConnection

from beanie._rights import Right
from beanie.auth import (
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Bearer,
    BearerTransport,
    BrowserSettings,
    HeaderTransport,
    Identifier,
    Identifiers,
    Issued,
    MFARealm,
    ProviderIdentity,
    RightsSettings,
    Role,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth._same_origin import check_allowed_origins, same_origin
from beanie.auth.external import ExternalJWTStrategy, Lookup
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.starlette import StarletteBackend
from beanie.exceptions import AuthSetupError, CSRFError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import Respond, answer, serve_routes
from tests.support.database import init

pytestmark = pytest.mark.feature

ISSUER = "https://acme.cloudflareaccess.com"
AUDIENCE = "a" * 64
HOST = "app.example.com"
PARTNER = "https://partner.example.com"
PASSWORD = "a long enough password"
OFF_WARNING = "same-origin check is off"


class Member(User):
    class Settings:
        name = "same_origin_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "same_origin_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "same_origin_tokens"
        indexes = Token.Settings.indexes


class MemberSocial(SocialAccount):
    class Settings:
        name = "same_origin_social"
        indexes = SocialAccount.Settings.indexes


class Gateway:
    def __init__(self) -> None:
        self.key = RSAKey.generate_key(2048, {"kid": "k1"})

    def route(self, path: str) -> Respond:
        body = json.dumps({"keys": [self.key.as_dict(private=False)]}).encode()
        return answer("200 OK", body, "Content-Type: application/jwk-set+json")

    def assertion(self) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": [AUDIENCE],
            "sub": "gw-1",
            "iat": now,
            "exp": now + 600,
        }
        return jws.serialize_compact(
            {"alg": "RS256", "kid": "k1", "typ": "JWT"},
            json.dumps(claims).encode(),
            self.key,
            algorithms=["RS256"],
        )


def build_fastapi(auth: Auth[Member], **options: Any) -> FastAPI:
    fa = FastAPIAuth(auth, browser_settings=BrowserSettings(**options))
    can_edit = fa.require(Right.EDIT)
    current = fa.current_user()
    app = FastAPI()
    add_beanie_error_handlers(app)

    @app.api_route("/posts", methods=["POST", "PUT", "PATCH", "DELETE"])
    def change(user: Annotated[Member, Depends(can_edit)]) -> dict[str, bool]:
        return {"ok": True}

    @app.get("/posts")
    async def read(user: Annotated[Member, Depends(current)]) -> list[str]:
        return []

    return app


@asynccontextmanager
async def gateway_context(
    tmp_path: Path, **options: Any
) -> AsyncIterator[tuple[Gateway, FastAPI, Auth[Member]]]:
    gateway = Gateway()
    async with serve_routes(tmp_path, gateway.route) as (base, transport):
        strategy = ExternalJWTStrategy.from_url(
            f"{base}/jwks",
            issuer=ISSUER,
            audience=AUDIENCE,
            user=Lookup("gw"),
            typ=("JWT",),
            scopes=(Right.READ, Right.EDIT),
            transport=transport,
        )
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            social=SocialSettings(social_model=MemberSocial),
            rights=RightsSettings(
                roles=[Role(name="editor", rights={Right.READ, Right.EDIT})]
            ),
            tokens=TokenSettings(
                policies={"api": Bearer()},
                backends=[
                    Backend(
                        HeaderTransport("Cf-Access-Jwt-Assertion"),
                        strategy,
                        credential_source="gateway",
                    ),
                    Backend(BasicTransport(), BasicStrategy()),
                ],
            ),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["editor"],
        )
        await auth.link_account(
            user, ProviderIdentity(provider="gw", subject="gw-1")
        )
        yield gateway, build_fastapi(auth, **options), auth


def http_client(app: FastAPI) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=f"https://{HOST}"
    )


def gateway_headers(gateway: Gateway, **more: str) -> dict[str, str]:
    return {"Cf-Access-Jwt-Assertion": gateway.assertion(), **more}


def asgi_connection(
    kind: str, method: str | None, headers: dict[str, str]
) -> HTTPConnection:
    scope: dict[str, Any] = {
        "type": kind,
        "scheme": "wss" if kind == "websocket" else "https",
        "server": (HOST, 443),
        "path": "/ws",
        "headers": [
            (k.lower().encode(), v.encode())
            for k, v in {**headers, "host": HOST}.items()
        ],
        "query_string": b"",
    }
    if method:
        scope["method"] = method
    return HTTPConnection(scope)


# -- pure same_origin and check_allowed_origins rules ------------------------


@pytest.mark.parametrize(
    "headers, passes",
    [
        ({"sec-fetch-site": "same-origin"}, True),
        ({"sec-fetch-site": "none"}, True),
        ({"sec-fetch-site": "cross-site"}, False),
        ({"sec-fetch-site": "same-site"}, False),
        ({"sec-fetch-site": ""}, False),
        ({"sec-fetch-site": "SAME-ORIGIN"}, False),
        (
            {"sec-fetch-site": "same-origin", "origin": "https://evil.test"},
            True,
        ),
        ({"origin": f"https://{HOST}"}, True),
        ({"origin": "https://evil.test"}, False),
        ({"origin": "null"}, False),
        ({"origin": f"http://{HOST}"}, False),
        ({"origin": f"https://{HOST}:8443"}, False),
        ({"origin": f"https://x.{HOST}"}, False),
        ({"origin": f"https://{HOST}.evil.test"}, False),
        ({"origin": f"https://{HOST}/"}, False),
        ({}, True),
    ],
)
def test_same_origin_header_rule(
    headers: dict[str, str], passes: bool
) -> None:
    assert same_origin(headers, scheme="https", host=HOST) is passes


def test_allowed_origins_exact_matching_and_normalization() -> None:
    assert same_origin(
        {"origin": "https://public.example.com"},
        scheme="http",
        host="10.0.0.5",
        allowed=("https://public.example.com",),
    )
    assert not same_origin(
        {"origin": "https://other.example.com"},
        scheme="http",
        host="10.0.0.5",
        allowed=("https://public.example.com",),
    )

    for site in ("cross-site", "same-site", "same-origin"):
        assert same_origin(
            {"sec-fetch-site": site, "origin": PARTNER},
            scheme="https",
            host=HOST,
            allowed=[PARTNER],
        )

    for bad_origin in (
        "https://evil.test",
        "https://x.partner.example.com",
        "https://partner.example.com.evil.test",
        "https://example.com",
        "https://partner.example.com:8443",
        "http://partner.example.com",
        "https://partner.example.com/",
        "null",
        "",
    ):
        for site in ("cross-site", "same-site"):
            assert not same_origin(
                {"sec-fetch-site": site, "origin": bad_origin},
                scheme="https",
                host=HOST,
                allowed=[PARTNER],
            )

    allowed = [
        "https://partner.example.com:8443",
        "http://dev.example.test:3000",
    ]
    ask = {"sec-fetch-site": "cross-site"}
    for origin, passes in (
        ("https://partner.example.com:8443", True),
        ("https://partner.example.com", False),
        ("http://dev.example.test:3000", True),
        ("http://dev.example.test:3001", False),
        ("http://dev.example.test", False),
    ):
        assert (
            same_origin(
                {**ask, "origin": origin},
                scheme="https",
                host=HOST,
                allowed=allowed,
            )
            is passes
        )

    assert same_origin(
        {**ask, "origin": "https://partner.example.com"},
        scheme="https",
        host=HOST,
        allowed=["https://PARTNER.example.com:443"],
    )
    assert not same_origin(
        {"sec-fetch-site": "cross-site"},
        scheme="https",
        host=HOST,
        allowed=[PARTNER],
    )


@pytest.mark.parametrize(
    "text",
    [
        "*",
        "https://*.example.com",
        "*.example.com",
        "https://partner.*",
        "^https://.*$",
        "https://(a|b).example.com",
        "partner.example.com",
        "https://",
        "https://partner.example.com/path",
        "https://partner.example.com/",
        "ftp://partner.example.com",
        "null",
        "",
    ],
)
def test_check_allowed_origins_refuses_patterns_and_invalid_origins(
    text: str,
) -> None:
    with pytest.raises(AuthSetupError) as raised:
        check_allowed_origins([text])
    assert "scheme://host" in str(raised.value)
    assert repr(text) in str(raised.value)


def test_check_allowed_origins_preserves_valid_list() -> None:
    assert check_allowed_origins(
        [PARTNER, "http://dev.example.test:3000"]
    ) == (
        PARTNER,
        "http://dev.example.test:3000",
    )


# -- FastAPI and Starlette gateway, Basic, Bearer, API key, WebSocket --------


async def test_fastapi_gateway_and_basic_same_origin_enforcement(
    tmp_path: Path,
) -> None:
    async with (
        init(Member, MemberIdentifier, MemberToken, MemberSocial),
        gateway_context(tmp_path) as (gateway, app, auth),
    ):
        raw = base64.b64encode(f"ann@example.com:{PASSWORD}".encode()).decode()
        basic = {"Authorization": f"Basic {raw}"}

        async with http_client(app) as http:
            # default is ON for gateway header and HTTP Basic
            for headers, status in (
                ({"Sec-Fetch-Site": "same-origin"}, 200),
                ({"Sec-Fetch-Site": "none"}, 200),
                ({"Sec-Fetch-Site": "cross-site"}, 403),
                ({"Sec-Fetch-Site": "same-site"}, 403),
                ({"Origin": f"https://{HOST}"}, 200),
                ({"Origin": "https://evil.test"}, 403),
                ({"Origin": "null"}, 403),
                ({}, 200),
            ):
                reply = await http.post(
                    "/posts", headers=gateway_headers(gateway, **headers)
                )
                assert reply.status_code == status

            refusal = await http.post(
                "/posts",
                headers=gateway_headers(
                    gateway, **{"Sec-Fetch-Site": "cross-site"}
                ),
            )
            assert refusal.status_code == 403
            assert "own page" in refusal.text

            # safe GET passes even cross-site
            assert (
                await http.get(
                    "/posts",
                    headers=gateway_headers(
                        gateway, **{"Sec-Fetch-Site": "cross-site"}
                    ),
                )
            ).status_code == 200

            # all mutating methods checked
            for method in ("PUT", "PATCH", "DELETE", "POST"):
                assert (
                    await http.request(
                        method,
                        "/posts",
                        headers=gateway_headers(
                            gateway, **{"Sec-Fetch-Site": "cross-site"}
                        ),
                    )
                ).status_code == 403

            # HTTP Basic checked on mutations, not reads
            assert (
                await http.post(
                    "/posts", headers={**basic, "Sec-Fetch-Site": "cross-site"}
                )
            ).status_code == 403
            assert (
                await http.post(
                    "/posts",
                    headers={**basic, "Sec-Fetch-Site": "same-origin"},
                )
            ).status_code == 200
            assert (await http.get("/posts", headers=basic)).status_code == 200

            # Bearer token is not asked
            user = await Member.find_one()
            assert user is not None
            issued = await auth.login(user, policy="api")
            assert isinstance(issued, Issued)
            auth.backends.append(Backend(BearerTransport(), TokenStrategy()))
            assert (
                await http.post(
                    "/posts",
                    headers={
                        "Authorization": f"Bearer {issued.token}",
                        "Sec-Fetch-Site": "cross-site",
                    },
                )
            ).status_code == 200


async def test_starlette_same_origin_websocket_http_and_basic(
    tmp_path: Path,
) -> None:
    async with (
        init(Member, MemberIdentifier, MemberToken, MemberSocial),
        gateway_context(tmp_path) as (gateway, _app, auth),
    ):
        backend = StarletteBackend(auth)
        token = gateway.assertion()

        # WebSocket checked for gateway header
        for headers, refused in (
            ({"Sec-Fetch-Site": "cross-site"}, True),
            ({"Sec-Fetch-Site": "same-site"}, True),
            ({"Origin": "https://evil.test"}, True),
            ({"Sec-Fetch-Site": "same-origin"}, False),
            ({"Origin": f"https://{HOST}"}, False),
            ({}, False),
        ):
            conn = asgi_connection(
                "websocket",
                None,
                {"Cf-Access-Jwt-Assertion": token, **headers},
            )
            if refused:
                with pytest.raises(CSRFError):
                    await backend.authenticate(conn)
            else:
                result = await backend.authenticate(conn)
                assert result is not None
                assert result[1].is_authenticated

        # HTTP POST refused cross-site, allowed same-origin, GET always allowed
        with pytest.raises(CSRFError):
            await backend.authenticate(
                asgi_connection(
                    "http",
                    "POST",
                    {
                        "Cf-Access-Jwt-Assertion": token,
                        "Sec-Fetch-Site": "cross-site",
                    },
                )
            )
        ok_post = await backend.authenticate(
            asgi_connection(
                "http",
                "POST",
                {
                    "Cf-Access-Jwt-Assertion": token,
                    "Sec-Fetch-Site": "same-origin",
                },
            )
        )
        assert ok_post is not None
        assert ok_post[1].is_authenticated

        ok_get = await backend.authenticate(
            asgi_connection(
                "http",
                "GET",
                {
                    "Cf-Access-Jwt-Assertion": token,
                    "Sec-Fetch-Site": "cross-site",
                },
            )
        )
        assert ok_get is not None
        assert ok_get[1].is_authenticated

        # HTTP Basic checked by default
        raw = base64.b64encode(f"ann@example.com:{PASSWORD}".encode()).decode()
        basic = {"Authorization": f"Basic {raw}"}
        with pytest.raises(CSRFError):
            await backend.authenticate(
                asgi_connection(
                    "http", "POST", {**basic, "Sec-Fetch-Site": "cross-site"}
                )
            )
        ok_basic = await backend.authenticate(
            asgi_connection(
                "http", "POST", {**basic, "Sec-Fetch-Site": "same-origin"}
            )
        )
        assert ok_basic is not None
        assert ok_basic[1].is_authenticated


async def test_client_api_key_header_is_not_checked_in_fastapi_or_starlette() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            social=SocialSettings(social_model=MemberSocial),
            rights=RightsSettings(
                roles=[Role(name="editor", rights={Right.READ, Right.EDIT})]
            ),
            tokens=TokenSettings(
                policies={"api": Bearer()},
                backends=[
                    Backend(
                        HeaderTransport("X-API-Key"),
                        TokenStrategy(kinds=("api",)),
                        credential_source="client",
                    )
                ],
            ),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["editor"],
        )
        issued = await auth.login(user, policy="api")
        assert isinstance(issued, Issued)
        app = build_fastapi(auth)
        async with http_client(app) as http:
            for site in ("cross-site", "same-site", "same-origin"):
                reply = await http.post(
                    "/posts",
                    headers={
                        "X-API-Key": issued.token,
                        "Sec-Fetch-Site": site,
                    },
                )
                assert reply.status_code == 200
            reply = await http.post(
                "/posts",
                headers={
                    "X-API-Key": issued.token,
                    "Origin": "https://evil.test",
                },
            )
            assert reply.status_code == 200

        backend = StarletteBackend(
            auth, browser_settings=BrowserSettings(same_origin=True)
        )
        result = await backend.authenticate(
            asgi_connection(
                "http",
                "POST",
                {"X-API-Key": issued.token, "Sec-Fetch-Site": "cross-site"},
            )
        )
        assert result is not None
        assert result[1].is_authenticated


async def test_allowed_origins_wildcards_refused_and_off_switch_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(ValidationError, match="is not an origin"):
        BrowserSettings(allowed_origins=("https://*.example.com",))
    with pytest.raises(ValidationError, match="is not an origin"):
        BrowserSettings(allowed_origins=("*",))

    async with (
        init(Member, MemberIdentifier, MemberToken, MemberSocial),
        gateway_context(tmp_path, allowed_origins=(PARTNER,)) as (
            gateway,
            app,
            auth,
        ),
    ):
        async with http_client(app) as http:
            assert (
                await http.post(
                    "/posts",
                    headers=gateway_headers(
                        gateway,
                        **{"Sec-Fetch-Site": "cross-site", "Origin": PARTNER},
                    ),
                )
            ).status_code == 200
            assert (
                await http.post(
                    "/posts",
                    headers=gateway_headers(
                        gateway,
                        **{
                            "Sec-Fetch-Site": "cross-site",
                            "Origin": "https://evil.test",
                        },
                    ),
                )
            ).status_code == 403
            assert (
                await http.post(
                    "/posts",
                    headers=gateway_headers(
                        gateway, **{"Sec-Fetch-Site": "cross-site"}
                    ),
                )
            ).status_code == 403
            assert (
                await http.get(
                    "/posts",
                    headers=gateway_headers(
                        gateway,
                        **{
                            "Sec-Fetch-Site": "cross-site",
                            "Origin": "https://evil.test",
                        },
                    ),
                )
            ).status_code == 200

        star_backend = StarletteBackend(
            auth,
            browser_settings=BrowserSettings(
                same_origin=True, allowed_origins=(PARTNER,)
            ),
        )
        allowed_result = await star_backend.authenticate(
            asgi_connection(
                "http",
                "POST",
                {
                    "Cf-Access-Jwt-Assertion": gateway.assertion(),
                    "Sec-Fetch-Site": "cross-site",
                    "Origin": PARTNER,
                },
            )
        )
        assert allowed_result is not None
        assert allowed_result[1].is_authenticated
        with pytest.raises(CSRFError):
            await star_backend.authenticate(
                asgi_connection(
                    "http",
                    "POST",
                    {
                        "Cf-Access-Jwt-Assertion": gateway.assertion(),
                        "Sec-Fetch-Site": "cross-site",
                        "Origin": "https://evil.test",
                    },
                )
            )

        # default on does not warn; same_origin=False warns once and allows cross-site
        caplog.clear()
        with caplog.at_level("WARNING", logger="beanie.auth"):
            build_fastapi(auth)
        assert not [
            r for r in caplog.records if "same-origin" in r.getMessage()
        ]

        caplog.clear()
        with caplog.at_level("WARNING", logger="beanie.auth"):
            off_app = build_fastapi(auth, same_origin=False)
        found = [r for r in caplog.records if OFF_WARNING in r.getMessage()]
        assert len(found) == 1
        assert found[0].levelname == "WARNING"
        async with http_client(off_app) as http:
            assert (
                await http.post(
                    "/posts",
                    headers=gateway_headers(
                        gateway, **{"Sec-Fetch-Site": "cross-site"}
                    ),
                )
            ).status_code == 200

        caplog.clear()
        with caplog.at_level("WARNING", logger="beanie.auth"):
            off_star = StarletteBackend(
                auth, browser_settings=BrowserSettings(same_origin=False)
            )
        assert (
            len([r for r in caplog.records if OFF_WARNING in r.getMessage()])
            == 1
        )
        off_result = await off_star.authenticate(
            asgi_connection(
                "http",
                "POST",
                {
                    "Cf-Access-Jwt-Assertion": gateway.assertion(),
                    "Sec-Fetch-Site": "cross-site",
                },
            )
        )
        assert off_result is not None
        assert off_result[1].is_authenticated
