"""BrowserSettings validation, IPv6/origin handling, prefixed cookie expiration, and settings-only adapter config."""

from http.cookies import SimpleCookie
from typing import Annotated, Any, cast

import httpx2
import pytest
from fastapi import Depends, FastAPI, Response
from pydantic import ValidationError

from beanie.auth import (
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    BrowserSettings,
    Identifier,
    Identifiers,
    MFARealm,
    PasswordHasher,
    Secrets,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.starlette import StarletteBackend
from beanie.auth.starlette.oauth import oauth_routes
from beanie.exceptions import AuthSetupError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a test password long enough"

LEGACY_BROWSER_KEYWORDS: dict[str, Any] = {
    "csrf": False,
    "same_origin": False,
    "allowed_origins": ("https://ui.example.test",),
    "csrf_cookie_name": "app_csrf",
    "csrf_header_name": "x-app-csrf",
    "cookie_secure": False,
    "cookie_samesite": "strict",
    "cookie_domain": "example.test",
    "cookie_path": "/app",
}
FASTAPI_KEYWORDS = tuple(LEGACY_BROWSER_KEYWORDS)
STARLETTE_KEYWORDS = (
    "csrf",
    "same_origin",
    "allowed_origins",
    "csrf_header_name",
)
OAUTH_KEYWORDS = (
    "csrf",
    "csrf_cookie_name",
    "cookie_secure",
    "cookie_samesite",
    "cookie_domain",
    "cookie_path",
)


class BrowserAccount(User):
    pass


class BrowserIdentifier(Identifier):
    pass


class BrowserToken(Token):
    pass


def browser_auth(
    *, tokens: TokenSettings | None = None
) -> Auth[BrowserAccount]:
    return Auth(
        user_model=BrowserAccount,
        identifier_model=BrowserIdentifier,
        token_model=BrowserToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.username()],
        tokens=tokens or TokenSettings(),
        secrets=Secrets(current=b"a" * 32),
        mfa=MFARealm.disabled(),
    )


async def submit_from_origin(
    *,
    base_url: str,
    origin: str,
    allowed_origins: tuple[str, ...] = (),
    extra_headers: dict[str, str] | None = None,
) -> httpx2.Response:
    async with init(BrowserAccount, BrowserIdentifier, BrowserToken):
        auth = browser_auth(
            tokens=TokenSettings(
                backends=[Backend(BasicTransport(), BasicStrategy())]
            )
        )
        await auth.register(
            identifiers={"username": "editor"}, password=PASSWORD
        )
        app = FastAPI()
        add_beanie_error_handlers(app)
        adapter = FastAPIAuth(
            auth,
            browser_settings=BrowserSettings(allowed_origins=allowed_origins),
        )
        current_user = adapter.current_user()

        @app.post("/submit")
        async def submit(
            user: Annotated[BrowserAccount, Depends(current_user)],
        ) -> Response:
            return Response(status_code=204)

        headers = {"Origin": origin, **(extra_headers or {})}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=base_url
        ) as client:
            return await client.post(
                "/submit",
                auth=("editor", PASSWORD),
                headers=headers,
            )


# -- origin validation and IPv6 origins ------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        "http://[::1]suffix",
        "http://[v1.example]",
        "https://app.example.test:0",
        "https://:hello@app.example.test",
        "https://app.example.test#",
        "https://app.example.test?",
        "https://app.example.test\t",
        "https://app.example.test/form",
    ],
)
def test_browser_settings_rejects_malformed_allowed_origins(
    origin: str,
) -> None:
    with pytest.raises(ValidationError, match="is not an origin"):
        BrowserSettings(allowed_origins=(origin,))


def test_an_ipv6_origin_can_be_listed_in_browser_settings() -> None:
    origin = "http://[2001:db8::1]:3000"
    settings = BrowserSettings(allowed_origins=(origin,))
    assert settings.allowed_origins == (origin,)


@pytest.mark.parametrize(
    "base_url, origin, allowed_origins, expected_status",
    [
        ("http://[fd00::1]:8000", "http://[fd00::1]:8000", (), 204),
        ("http://[fd00::1]:8000", "http://[fd00::2]:8000", (), 403),
        ("http://[fd00::1]:8000", "http://[fd00::1]:8001", (), 403),
        (
            "http://backend.example.test:8000",
            "http://[2001:db8::1]:3000",
            ("http://[2001:db8::1]:3000",),
            204,
        ),
    ],
)
async def test_fastapi_enforces_own_and_listed_ipv6_origins(
    base_url: str,
    origin: str,
    allowed_origins: tuple[str, ...],
    expected_status: int,
) -> None:
    response = await submit_from_origin(
        base_url=base_url, origin=origin, allowed_origins=allowed_origins
    )
    assert response.status_code == expected_status
    if expected_status == 403:
        detail = response.json()["detail"]
        assert detail["code"] == "csrf"
        assert detail["message"]
        assert detail["hint"]


@pytest.mark.parametrize("suffix", ["#", "?"])
async def test_incoming_origins_with_empty_delimiters_fall_back_to_fetch_metadata(
    suffix: str,
) -> None:
    base = "https://app.example.test"
    refused = await submit_from_origin(base_url=base, origin=f"{base}{suffix}")
    assert refused.status_code == 403
    detail = refused.json()["detail"]
    assert detail["code"] == "csrf"
    assert detail["message"]
    assert detail["hint"]
    accepted = await submit_from_origin(
        base_url=base,
        origin=f"{base}{suffix}",
        extra_headers={"Sec-Fetch-Site": "same-origin"},
    )
    assert accepted.status_code == 204


# -- cookie prefix attributes on login and logout --------------------------


@pytest.mark.parametrize(
    "prefix, path, domain, samesite",
    [
        ("__Host-", "/", None, "lax"),
        ("__Secure-", "/app", "app.example.test", "strict"),
    ],
)
async def test_logout_expires_the_prefixed_cookies_with_the_login_attributes(
    prefix: str,
    path: str,
    domain: str | None,
    samesite: str,
) -> None:
    async with init(BrowserAccount, BrowserIdentifier, BrowserToken):
        session_name, csrf_name = f"{prefix}session", f"{prefix}csrf"
        auth = browser_auth(tokens=TokenSettings(cookie_name=session_name))
        username = f"account-{prefix.lower().strip('_-')}"
        await auth.register(
            identifiers={"username": username}, password=PASSWORD
        )
        app = FastAPI()
        add_beanie_error_handlers(app)
        adapter = FastAPIAuth(
            auth,
            browser_settings=BrowserSettings(
                csrf_cookie_name=csrf_name,
                cookie_path=path,
                cookie_domain=domain,
                cookie_samesite=samesite,
            ),
        )
        app.include_router(adapter.router(), prefix="/app/auth")
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://app.example.test",
        ) as client:
            login = await client.post(
                "/app/auth/login",
                json={"identifier": username, "password": PASSWORD},
            )
            assert login.status_code == 204
            csrf = client.cookies[csrf_name]
            logout = await client.post(
                "/app/auth/logout", headers={"x-csrf-token": csrf}
            )
        assert logout.status_code == 204

        active = SimpleCookie()
        for header in login.headers.get_list("set-cookie"):
            active.load(header)
        expired = SimpleCookie()
        for header in logout.headers.get_list("set-cookie"):
            expired.load(header)
        for name in (session_name, csrf_name):
            assert active[name]["secure"] is True
            assert active[name]["path"] == path
            assert active[name]["domain"] == (domain or "")
            assert active[name]["samesite"] == samesite
            assert expired[name].value == ""
            assert expired[name]["max-age"] == "0"
            for attribute in ("path", "domain", "secure", "samesite"):
                assert expired[name][attribute] == active[name][attribute], (
                    name,
                    attribute,
                )


# -- BrowserSettings immutability, validation, and adapter attributes ------


def test_configured_adapter_policy_attributes_are_read_only() -> None:
    auth = browser_auth()
    settings = BrowserSettings(csrf=False)
    for adapter in (
        FastAPIAuth(auth, browser_settings=settings),
        StarletteBackend(auth, browser_settings=settings),
    ):
        untyped = cast("Any", adapter)
        with pytest.raises(AttributeError, match="csrf"):
            untyped.csrf = True
        assert adapter.csrf is False


@pytest.mark.parametrize(
    "override, field",
    [
        ({"allowed_origins": 42}, "allowed_origins"),
        ({"cookie_samesite": 42}, "cookie_samesite"),
    ],
)
def test_settings_leave_invalid_data_types_to_pydantic(
    override: dict[str, Any], field: str
) -> None:
    with pytest.raises(ValidationError, match=field):
        BrowserSettings(**override)


def test_adapter_policy_attributes_report_configured_values() -> None:
    auth = browser_auth()
    settings = BrowserSettings(
        csrf=False,
        csrf_header_name="X-App-CsRf",
        allowed_origins=("https://ui.example.test",),
        cookie_samesite="StRiCt",
    )
    fastapi = FastAPIAuth(auth, browser_settings=settings)
    for adapter in (
        fastapi,
        StarletteBackend(auth, browser_settings=settings),
    ):
        assert adapter.csrf is False
        assert adapter.csrf_header_name == "x-app-csrf"
        assert adapter.allowed_origins == ("https://ui.example.test",)
    assert fastapi.cookie_domain is None
    assert fastapi.cookie_path == "/"
    assert fastapi.cookie_samesite == "strict"


def test_browser_settings_are_immutable_and_refuse_unknown_fields() -> None:
    settings = BrowserSettings(cookie_path="/app")
    assert (
        FastAPIAuth(browser_auth(), browser_settings=settings).cookie_path
        == "/app"
    )
    with pytest.raises(ValidationError, match="frozen"):
        settings.cookie_path = "/other"
    assert settings.cookie_path == "/app"
    with pytest.raises(ValidationError, match="extra"):
        BrowserSettings.model_validate({"secure_cookie": False})


@pytest.mark.parametrize(
    "values, message",
    [
        ({"cookie_samesite": "bogus"}, "is unknown"),
        ({"cookie_samesite": "none", "cookie_secure": False}, "Secure cookie"),
        ({"cookie_samesite": "none", "csrf": False}, "csrf=True"),
        (
            {"allowed_origins": ["https://app.example.test/form"]},
            "is not an origin",
        ),
    ],
)
def test_browser_settings_validate_policy_on_construction(
    values: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        BrowserSettings.model_validate(values)


@pytest.mark.parametrize(
    "cookie_name, override, message",
    [
        ("__Host-session", {"cookie_domain": "app.example.test"}, "Domain"),
        ("__Host-session", {"cookie_path": "/app"}, "path /"),
        ("session", {"csrf_cookie_name": "session"}, "overwrite"),
    ],
)
def test_oauth_rejects_invalid_browser_cookie_settings_at_setup(
    cookie_name: str, override: dict[str, Any], message: str
) -> None:
    with pytest.raises(AuthSetupError, match=message) as raised:
        oauth_routes(
            browser_auth(tokens=TokenSettings(cookie_name=cookie_name)),
            base_url="https://app.example.test",
            browser_settings=BrowserSettings(**override),
        )
    assert raised.value.beanie_hint


# -- BrowserSettings is the only way to configure browser policy -----------


@pytest.mark.parametrize("keyword", FASTAPI_KEYWORDS)
def test_fastapi_auth_takes_no_single_browser_keyword(keyword: str) -> None:
    with pytest.raises(TypeError, match=keyword):
        FastAPIAuth(
            browser_auth(), **{keyword: LEGACY_BROWSER_KEYWORDS[keyword]}
        )


@pytest.mark.parametrize("keyword", STARLETTE_KEYWORDS)
def test_starlette_backend_takes_no_single_browser_keyword(
    keyword: str,
) -> None:
    with pytest.raises(TypeError, match=keyword):
        StarletteBackend(
            browser_auth(), **{keyword: LEGACY_BROWSER_KEYWORDS[keyword]}
        )


@pytest.mark.parametrize("keyword", OAUTH_KEYWORDS)
def test_oauth_routes_take_no_single_browser_keyword(keyword: str) -> None:
    with pytest.raises(TypeError, match=keyword):
        oauth_routes(
            browser_auth(),
            base_url="https://app.example.test",
            **{keyword: LEGACY_BROWSER_KEYWORDS[keyword]},
        )


def test_browser_settings_alone_configures_every_adapter() -> None:
    auth = browser_auth()
    settings = BrowserSettings(
        csrf=False, csrf_header_name="x-app-csrf", cookie_path="/app"
    )
    assert FastAPIAuth(auth, browser_settings=settings).cookie_path == "/app"
    backend = StarletteBackend(auth, browser_settings=settings)
    assert backend.csrf is False
    assert backend.csrf_header_name == "x-app-csrf"
    routes = oauth_routes(
        auth, base_url="https://app.example.test", browser_settings=settings
    )
    assert len(routes) > 0
    assert any(
        getattr(route, "path", "").endswith("/callback") for route in routes
    )


def test_no_settings_means_safe_browser_defaults() -> None:
    adapter = FastAPIAuth(browser_auth())
    assert adapter.csrf is True
    assert adapter.same_origin is True
    assert adapter.allowed_origins == ()
    assert adapter.csrf_cookie_name == "beanie_csrf"
    assert adapter.csrf_header_name == "x-csrf-token"
    assert adapter.cookie_secure is True
    assert adapter.cookie_samesite == "lax"
    assert adapter.cookie_domain is None
    assert adapter.cookie_path == "/"
