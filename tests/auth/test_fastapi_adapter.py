"""FastAPI auth adapter: cookies, CSRF, bearer/refresh tokens, registration, dependencies, MFA refusal, OpenAPI."""

import base64
import hashlib
import hmac
import struct
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import httpx2
import pytest
from fastapi import Depends, FastAPI, Request

from beanie._modes import Mode
from beanie._rights import Right
from beanie.actions import Insert, after_event
from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Bearer,
    BearerTransport,
    BrowserSettings,
    CookieTransport,
    HeaderTransport,
    Identifier,
    Identifiers,
    Issued,
    JWTConfig,
    LoginRefused,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    RightsSettings,
    Role,
    Secrets,
    Session,
    SessionStrategy,
    Token,
    TokenLimit,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth._mfa import MFA, Factor, RecoveryCode
from beanie.auth.csrf import csrf_token
from beanie.auth.fastapi import FastAPIAuth
from beanie.fastapi import add_beanie_error_handlers
from beanie.fields import PydanticObjectId
from tests.support.auth_providers import DEFAULT_START, MovableClock
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
AFTER_TOKEN_INSERT: list[Callable[[], None]] = []


class WebAccount(User):
    company: str | None = None


class WebIdentifier(Identifier):
    pass


class WebToken(Token):
    @after_event(Insert)
    def run_after_insert(self) -> None:
        if AFTER_TOKEN_INSERT:
            AFTER_TOKEN_INSERT.pop(0)()


def assert_error_detail(
    response: httpx2.Response, status: int, code: str
) -> dict[str, Any]:
    assert response.status_code == status
    detail = response.json()["detail"]
    assert detail["code"] == code
    assert detail["message"]
    assert detail["hint"]
    return detail


class RegistrationHasher(PasswordHasher):
    def __init__(self) -> None:
        super().__init__(scrypt_n=2**12)
        self.preparations = 0

    def hash(self, password: str) -> str:
        self.preparations += 1
        return super().hash(password)


class UnknownTransport:
    """A transport that FastAPI has no OpenAPI security scheme for."""

    scheme = "custom"

    def extract(self, request: RequestInfo) -> None:
        return None


class CountingStrategy:
    def __init__(self) -> None:
        self._inner = TokenStrategy()
        self.calls = 0

    async def identify(
        self, auth: Any, credential: Any, request: RequestInfo
    ) -> Any:
        self.calls += 1
        return await self._inner.identify(auth, credential, request)


class RefusingLoginAuth(Auth[WebAccount]):
    def __init__(self, *, refuse_after_mfa: bool) -> None:
        super().__init__(
            user_model=WebAccount,
            identifier_model=WebIdentifier,
            token_model=WebToken,
            hasher=PasswordHasher(scrypt_n=2**12),
            identifiers=[Identifiers.email()],
            mfa=MFARealm.required(),
            secrets=Secrets(b"a" * 32),
        )
        self.refuse_after_mfa = refuse_after_mfa
        self.refused_users: list[PydanticObjectId | None] = []

    async def login(
        self,
        user: WebAccount,
        *,
        second_factor: str | None = None,
        **kwargs: Any,
    ) -> Issued | LoginRefused:
        if self.refuse_after_mfa and second_factor is None:
            return await super().login(user, **kwargs)
        self.refused_users.append(user.id)
        return LoginRefused()


def totp_code_now(secret: str) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(datetime.now(UTC).timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def make_auth(**extra: Any) -> Auth[WebAccount]:
    options: dict[str, Any] = {
        "hasher": PasswordHasher(scrypt_n=2**12),
        "clock": lambda: DEFAULT_START,
        "rights": RightsSettings(
            roles=[
                Role(name="viewer", rights={Right.READ}),
                Role(name="editor", rights={Right.READ, Right.EDIT}),
            ]
        ),
    }
    options.update(extra)
    options.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=WebAccount,
        identifier_model=WebIdentifier,
        token_model=WebToken,
        identifiers=[Identifiers.email(), Identifiers.username()],
        **options,
    )


def make_app(auth: Auth[WebAccount], *, register: bool = False) -> FastAPI:
    fa = FastAPIAuth(auth)
    current_user = fa.current_user()
    maybe_user = fa.current_user(optional=True)
    can_edit = fa.require(Right.EDIT)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(
        fa.router(register=register, policies=("web", "api", "mobile")),
        prefix="/auth",
    )

    @app.get("/me-dep")
    async def me_dep(
        user: Annotated[WebAccount, Depends(current_user)],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    @app.get("/maybe")
    async def maybe(
        user: Annotated[WebAccount | None, Depends(maybe_user)],
    ) -> dict[str, bool]:
        return {"anonymous": user is None}

    @app.post("/posts")
    async def make_post(
        user: Annotated[WebAccount, Depends(can_edit)],
    ) -> dict[str, bool]:
        return {"ok": True}

    @app.get("/posts")
    async def read_posts(
        user: Annotated[WebAccount, Depends(current_user)],
    ) -> list[Any]:
        return []

    return app


def client_for(app: FastAPI) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://test"
    )


async def web_login(
    client: httpx2.AsyncClient,
    identifier: str = "ann",
    password: str = PASSWORD,
) -> httpx2.Response:
    return await client.post(
        "/auth/login", json={"identifier": identifier, "password": password}
    )


async def token_login(
    client: httpx2.AsyncClient,
    policy: str,
    identifier: str = "ann",
    password: str = PASSWORD,
) -> httpx2.Response:
    return await client.post(
        "/auth/login",
        params={"policy": policy},
        json={"identifier": identifier, "password": password},
    )


def schemes_of(auth: Auth[WebAccount]) -> dict[str, Any]:
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)

    @app.get("/me")
    async def me(
        user: Annotated[WebAccount, Depends(fa.current_user())],
    ) -> dict[str, Any]:
        return {}

    return app.openapi()["components"]["securitySchemes"]


@pytest.fixture(autouse=True)
def clear_token_hooks():
    AFTER_TOKEN_INSERT.clear()
    yield
    AFTER_TOKEN_INSERT.clear()


@pytest.fixture
async def auth():
    async with init(WebAccount, WebIdentifier, WebToken):
        yield make_auth()


@pytest.fixture
async def ann(auth: Auth[WebAccount]) -> WebAccount:
    return await auth.register(
        identifiers={"email": "ann@example.com", "username": "ann"},
        password=PASSWORD,
        roles=["editor"],
    )


@pytest.fixture
async def bob(auth: Auth[WebAccount]) -> WebAccount:
    return await auth.register(
        identifiers={"email": "bob@example.com", "username": "bob"},
        password=PASSWORD,
        roles=["viewer"],
    )


@pytest.fixture
async def client(auth: Auth[WebAccount]):
    async with client_for(make_app(auth)) as c:
        yield c


# -- login and logout with the cookie --------------------------------------


async def test_web_login_sets_cookie(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    response = await web_login(client)
    assert response.status_code == 204
    cookie = response.headers["set-cookie"].lower()
    assert "beanie_session=bns_" in cookie
    assert "httponly" in cookie
    assert "secure" in cookie
    assert "samesite=lax" in cookie
    me = await client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["roles"] == ["editor"]


async def test_wrong_password_is_401(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    response = await web_login(client, password="not the password")
    assert_error_detail(response, 401, "bad_credentials")
    assert response.headers["www-authenticate"]
    assert "set-cookie" not in response.headers


async def test_unknown_user_is_the_same_401(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    wrong_password = await web_login(client, password="not the password")
    unknown_user = await web_login(client, identifier="nobody")
    assert unknown_user.status_code == wrong_password.status_code == 401
    assert unknown_user.json() == wrong_password.json()
    assert_error_detail(unknown_user, 401, "bad_credentials")
    assert (
        unknown_user.headers["www-authenticate"]
        == wrong_password.headers["www-authenticate"]
    )
    assert "set-cookie" not in unknown_user.headers


async def test_too_many_attempts_is_429(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    response: httpx2.Response | None = None
    for _ in range(30):
        response = await web_login(client, password="wrong wrong wrong")
        if response.status_code == 429:
            break
    assert response is not None
    assert_error_detail(response, 429, "too_many_attempts")
    assert int(response.headers["retry-after"]) > 0


async def test_me_never_shows_the_password_hash(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    await web_login(client)
    body = (await client.get("/auth/me")).json()
    assert "password_hash" not in body
    assert body["id"] == str(ann.id)


async def test_me_without_login_is_401(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    response = await client.get("/auth/me")
    assert_error_detail(response, 401, "unauthenticated")
    assert response.headers["www-authenticate"]


async def test_logout_ends_the_session(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    await web_login(client)
    csrf = client.cookies.get("beanie_csrf")
    assert csrf is not None
    response = await client.post(
        "/auth/logout", headers={"x-csrf-token": csrf}
    )
    assert response.status_code == 204
    assert (await client.get("/auth/me")).status_code == 401


# -- CSRF ------------------------------------------------------------------


async def test_cookie_login_sets_a_csrf_cookie_js_can_read(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    response = await web_login(client)
    csrf_cookies = [
        value
        for value in response.headers.get_list("set-cookie")
        if value.startswith("beanie_csrf=")
    ]
    assert len(csrf_cookies) == 1
    assert "httponly" not in csrf_cookies[0].lower()


async def test_changing_request_with_cookie_needs_the_csrf_header(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    await web_login(client)
    missing = await client.post("/posts")
    assert_error_detail(missing, 403, "csrf")
    wrong = await client.post("/posts", headers={"x-csrf-token": "nope"})
    assert_error_detail(wrong, 403, "csrf")
    csrf = client.cookies.get("beanie_csrf")
    assert csrf is not None
    good = await client.post("/posts", headers={"x-csrf-token": csrf})
    assert good.status_code == 200


async def test_reading_with_cookie_needs_no_csrf_header(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    await web_login(client)
    assert (await client.get("/posts")).status_code == 200


async def test_csrf_token_of_another_session_is_refused(
    auth: Auth[WebAccount], ann: WebAccount, bob: WebAccount
) -> None:
    async with (
        client_for(make_app(auth)) as one,
        client_for(make_app(auth)) as two,
    ):
        await web_login(one, "ann")
        await web_login(two, "ann")
        stolen = two.cookies.get("beanie_csrf")
        assert stolen is not None
        response = await one.post("/posts", headers={"x-csrf-token": stolen})
        assert_error_detail(response, 403, "csrf")


async def test_bearer_token_needs_no_csrf(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    issued = (await token_login(client, "api")).json()
    client.cookies.clear()
    response = await client.post(
        "/posts",
        headers={"authorization": f"Bearer {issued['access_token']}"},
    )
    assert response.status_code == 200


async def test_a_session_in_a_header_needs_no_csrf_token() -> None:
    async with init(WebAccount, WebIdentifier, WebToken):
        auth = make_auth(
            tokens=TokenSettings(
                policies={"web": Session()},
                backends=[
                    Backend(CookieTransport("sid"), SessionStrategy()),
                    Backend(
                        HeaderTransport("X-Session"),
                        SessionStrategy(),
                        credential_source="client",
                    ),
                ],
            )
        )
        ann = await auth.register(
            identifiers={"username": "ann"}, password=PASSWORD, roles=[]
        )
        issued = await auth.login(ann)
        assert isinstance(issued, Issued)
        fa = FastAPIAuth(auth)
        app = FastAPI()
        add_beanie_error_handlers(app)

        @app.post("/write")
        async def write(
            user: Annotated[WebAccount, Depends(fa.current_user())],
        ) -> dict[str, bool]:
            return {"ok": True}

        async with client_for(app) as c:
            by_header = await c.post(
                "/write", headers={"X-Session": issued.token}
            )
            assert by_header.status_code == 200
            c.cookies.set("sid", issued.token)
            by_cookie = await c.post("/write")
            assert by_cookie.status_code == 403


# -- tokens for scripts and phones -----------------------------------------


async def test_api_login_gives_a_bearer_token_in_the_rfc_6749_shape(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    response = await token_login(client, "api")
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"].startswith("bna_")
    assert "refresh_token" not in body
    assert "set-cookie" not in response.headers
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    me = await client.get(
        "/auth/me", headers={"authorization": f"Bearer {body['access_token']}"}
    )
    assert me.status_code == 200


async def test_mobile_login_gives_access_and_refresh(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    body = (await token_login(client, "mobile")).json()
    assert body["token_type"] == "bearer"
    assert body["access_token"].startswith("bnt_")
    assert body["refresh_token"].startswith("bnr_")
    assert body["expires_in"] == 900


async def test_refresh_rotates_the_pair(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    first = (await token_login(client, "mobile")).json()
    response = await client.post(
        "/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert response.status_code == 200
    second = response.json()
    assert second["expires_in"] == 900
    assert second["access_token"] != first["access_token"]
    assert second["refresh_token"] != first["refresh_token"]
    assert response.headers["cache-control"] == "no-store"
    old = await client.get(
        "/auth/me",
        headers={"authorization": f"Bearer {first['access_token']}"},
    )
    assert old.status_code == 401
    new = await client.get(
        "/auth/me",
        headers={"authorization": f"Bearer {second['access_token']}"},
    )
    assert new.status_code == 200


async def test_reusing_a_refresh_token_revokes_the_login(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    first = (await token_login(client, "mobile")).json()
    second = (
        await client.post(
            "/auth/refresh", json={"refresh_token": first["refresh_token"]}
        )
    ).json()
    again = await client.post(
        "/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert again.status_code == 400
    assert again.json() == {"error": "invalid_grant"}
    after = await client.get(
        "/auth/me",
        headers={"authorization": f"Bearer {second['access_token']}"},
    )
    assert after.status_code == 401


async def test_refresh_with_a_wrong_token_is_invalid_grant(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    response = await client.post("/auth/refresh", json={"refresh_token": "x"})
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_grant"}


async def test_a_refresh_that_asks_for_a_retry_is_503_not_invalid_grant() -> (
    None
):
    """A valid token and a slow storage return 503 temporarily_unavailable,
    never invalid_grant, and never echo the refresh token."""
    clock = MovableClock()
    async with init(WebAccount, WebIdentifier, WebToken):
        auth = make_auth(
            clock=clock,
            tokens=TokenSettings(
                policies={
                    "mobile": AccessRefresh(
                        access_format="jwt",
                        access_ttl=timedelta(seconds=1),
                        refresh_ttl=timedelta(days=1),
                    )
                },
                jwt=JWTConfig(
                    secret=b"j" * 32,
                    issuer="https://local.example.test",
                    audience="records",
                    leeway=timedelta(0),
                ),
            ),
        )
        await auth.register(
            identifiers={"email": "ann@example.com", "username": "ann"},
            password=PASSWORD,
        )
        async with client_for(make_app(auth)) as c:
            first = (await token_login(c, "mobile")).json()
            AFTER_TOKEN_INSERT.append(lambda: clock.advance(seconds=2))
            response = await c.post(
                "/auth/refresh", json={"refresh_token": first["refresh_token"]}
            )
        assert response.status_code == 503
        assert response.json() == {"error": "temporarily_unavailable"}
        assert response.headers["cache-control"] == "no-store"
        assert first["refresh_token"] not in response.text


async def test_unknown_policy_is_400(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    response = await token_login(client, "nope")
    assert_error_detail(response, 400, "unknown_policy")


async def test_bearer_logout_revokes_the_token(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    body = (await token_login(client, "api")).json()
    headers = {"authorization": f"Bearer {body['access_token']}"}
    assert (
        await client.post("/auth/logout", headers=headers)
    ).status_code == 204
    assert (await client.get("/auth/me", headers=headers)).status_code == 401


async def test_allowed_policies_can_be_limited(
    auth: Auth[WebAccount], ann: WebAccount
) -> None:
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(policies=["web"]), prefix="/auth")
    async with client_for(app) as c:
        refused = await token_login(c, "api")
        assert_error_detail(refused, 400, "unknown_policy")
        assert (await web_login(c)).status_code == 204


# -- register --------------------------------------------------------------


async def test_register_is_off_by_default(client: httpx2.AsyncClient) -> None:
    response = await client.post(
        "/auth/register",
        json={"identifiers": {"email": "x@example.com"}, "password": PASSWORD},
    )
    assert response.status_code == 404


async def test_register_when_asked(auth: Auth[WebAccount]) -> None:
    async with client_for(make_app(auth, register=True)) as c:
        response = await c.post(
            "/auth/register",
            json={
                "identifiers": {"email": "new@example.com"},
                "password": PASSWORD,
            },
        )
        assert response.status_code == 202
        assert response.json() == {"status": "received"}
    user = await auth.find_user("email", "new@example.com")
    assert user is not None
    assert user.roles == []


async def test_register_answers_the_same_for_a_taken_identifier(
    auth: Auth[WebAccount],
) -> None:
    body = {
        "identifiers": {"email": "new@example.com"},
        "password": PASSWORD,
    }
    async with client_for(make_app(auth, register=True)) as c:
        first = await c.post("/auth/register", json=body)
        again = await c.post("/auth/register", json=body)
    assert (first.status_code, first.json()) == (
        again.status_code,
        again.json(),
    )
    assert await WebAccount.count() == 1


@pytest.mark.parametrize(
    "email, seed_existing",
    [
        ("successful-registration@example.com", False),
        ("local-registration@example.com", True),
    ],
    ids=["success", "refusal"],
)
async def test_registration_prepares_the_password_once(
    email: str, seed_existing: bool
) -> None:
    async with init(WebAccount, WebIdentifier, WebToken):
        hasher = RegistrationHasher()
        auth = make_auth(hasher=hasher)
        identifiers = {"email": email}
        if seed_existing:
            await auth.register(identifiers=identifiers)

        async with client_for(make_app(auth, register=True)) as c:
            reply = await c.post(
                "/auth/register",
                json={"identifiers": identifiers, "password": PASSWORD},
            )

        assert reply.status_code == 202
        assert reply.json() == {"status": "received"}
        assert hasher.preparations == 1
        assert await auth.find_user("email", email) is not None
        assert await WebAccount.count() == 1


async def test_register_has_an_attempt_limit(auth: Auth[WebAccount]) -> None:
    response: httpx2.Response | None = None
    async with client_for(make_app(auth, register=True)) as c:
        for number in range(30):
            response = await c.post(
                "/auth/register",
                json={
                    "identifiers": {"email": f"n{number}@example.com"},
                    "password": PASSWORD,
                },
            )
            if response.status_code == 429:
                break
    assert response is not None
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0
    assert await WebAccount.count() < 30


async def test_register_cannot_set_roles_or_superuser(
    auth: Auth[WebAccount],
) -> None:
    async with client_for(make_app(auth, register=True)) as c:
        response = await c.post(
            "/auth/register",
            json={
                "identifiers": {"email": "sneaky@example.com"},
                "password": PASSWORD,
                "roles": ["editor"],
                "is_superuser": True,
            },
        )
        assert response.status_code == 202
    user = await auth.find_user("email", "sneaky@example.com")
    assert user is not None
    assert user.roles == []
    assert not auth.is_administrator(user)


async def test_register_weak_password_is_422(auth: Auth[WebAccount]) -> None:
    async with client_for(make_app(auth, register=True)) as c:
        response = await c.post(
            "/auth/register",
            json={"identifiers": {"email": "w@example.com"}, "password": "1"},
        )
        assert_error_detail(response, 422, "weak_password")


async def test_register_bad_identifier_is_422(auth: Auth[WebAccount]) -> None:
    async with client_for(make_app(auth, register=True)) as c:
        response = await c.post(
            "/auth/register",
            json={
                "identifiers": {"email": "not an email"},
                "password": PASSWORD,
            },
        )
        assert_error_detail(response, 422, "identifier")


# -- dependencies ----------------------------------------------------------


async def test_current_user_dependency(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    assert (await client.get("/me-dep")).status_code == 401
    await web_login(client)
    response = await client.get("/me-dep")
    assert response.json() == {"id": str(ann.id)}


async def test_optional_current_user(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    assert (await client.get("/maybe")).json() == {"anonymous": True}
    await web_login(client)
    assert (await client.get("/maybe")).json() == {"anonymous": False}


async def test_inactive_user_loses_access(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    await web_login(client)
    await ann.set({WebAccount.is_active: False})
    assert (await client.get("/me-dep")).status_code == 401


async def test_require_checks_the_permission(
    auth: Auth[WebAccount], ann: WebAccount, bob: WebAccount
) -> None:
    async with (
        client_for(make_app(auth)) as editor_client,
        client_for(make_app(auth)) as viewer_client,
    ):
        await web_login(editor_client, "ann")
        await web_login(viewer_client, "bob")
        for c in (editor_client, viewer_client):
            token = c.cookies.get("beanie_csrf")
            assert token is not None
            c.headers["x-csrf-token"] = token
        assert (await editor_client.post("/posts")).status_code == 200
        denied = await viewer_client.post("/posts")
        assert_error_detail(denied, 403, "not_allowed")
        assert (await viewer_client.get("/posts")).status_code == 200


async def test_require_without_login_is_401_not_403(
    client: httpx2.AsyncClient,
) -> None:
    response = await client.post("/posts")
    assert_error_detail(response, 401, "unauthenticated")


async def test_scopes_of_a_token_narrow_require(
    auth: Auth[WebAccount], ann: WebAccount
) -> None:
    issued = await auth.login(
        ann,
        policy="api",
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
    )
    assert isinstance(issued, Issued)
    async with client_for(make_app(auth)) as c:
        headers = {"authorization": f"Bearer {issued.token}"}
        denied = await c.post("/posts", headers=headers)
        assert_error_detail(denied, 403, "not_allowed")
        assert (await c.get("/posts", headers=headers)).status_code == 200


async def test_basic_transport_is_used_when_the_backends_have_it(
    auth: Auth[WebAccount], ann: WebAccount
) -> None:
    auth.backends.append(Backend(BasicTransport(), BasicStrategy()))
    async with client_for(make_app(auth)) as c:
        response = await c.get("/me-dep", auth=("ann", PASSWORD))
        assert response.status_code == 200
        schemes = (await c.get("/openapi.json")).json()["components"][
            "securitySchemes"
        ]
        assert any(s.get("scheme") == "basic" for s in schemes.values())


async def test_basic_credentials_log_a_request_in() -> None:
    async with init(WebAccount, WebIdentifier, WebToken):
        auth = make_auth(
            tokens=TokenSettings(
                backends=[Backend(BasicTransport(), BasicStrategy())],
                policies={"web": Session()},
            )
        )
        await auth.register(
            identifiers={"username": "ann"}, password=PASSWORD, roles=[]
        )
        fa = FastAPIAuth(auth)
        app = FastAPI()
        add_beanie_error_handlers(app)

        @app.get("/me")
        async def me(
            user: Annotated[WebAccount, Depends(fa.current_user())],
        ) -> dict[str, list[str]]:
            return {"roles": user.roles}

        async with client_for(app) as c:
            anonymous = await c.get("/me")
            assert anonymous.status_code == 401
            assert anonymous.headers["www-authenticate"] == "Basic"
            encoded = base64.b64encode(f"ann:{PASSWORD}".encode()).decode()
            ok = await c.get(
                "/me", headers={"Authorization": f"Basic {encoded}"}
            )
            assert ok.status_code == 200
            wrong = base64.b64encode(b"ann:wrong password!!").decode()
            refused = await c.get(
                "/me", headers={"Authorization": f"Basic {wrong}"}
            )
            assert refused.status_code == 401


async def test_basic_utf8_non_ascii_password_authenticates_and_preserves_openapi() -> (
    None
):
    utf8_password = "pässwörd-пароль-密码"
    async with init(WebAccount, WebIdentifier, WebToken):
        auth = make_auth(
            tokens=TokenSettings(
                backends=[Backend(BasicTransport(), BasicStrategy())],
                policies={"web": Session()},
            )
        )
        user = await auth.register(
            identifiers={"username": "ann"}, password=utf8_password, roles=[]
        )
        fa = FastAPIAuth(auth)
        app = FastAPI()
        add_beanie_error_handlers(app)

        @app.get("/me")
        async def me(
            user: Annotated[WebAccount, Depends(fa.current_user())],
        ) -> dict[str, str]:
            return {"id": str(user.id)}

        async with client_for(app) as c:
            encoded = base64.b64encode(f"ann:{utf8_password}".encode()).decode(
                "ascii"
            )
            ok = await c.get(
                "/me", headers={"Authorization": f"Basic {encoded}"}
            )
            assert ok.status_code == 200, ok.text
            assert ok.json() == {"id": str(user.id)}

            wrong_encoded = base64.b64encode(
                "ann:wröng-пароль".encode()
            ).decode("ascii")
            refused = await c.get(
                "/me", headers={"Authorization": f"Basic {wrong_encoded}"}
            )
            assert_error_detail(refused, 401, "unauthenticated")
            assert refused.headers["www-authenticate"] == "Basic"

            spec = (await c.get("/openapi.json")).json()
            schemes = spec["components"]["securitySchemes"]
            basic_names = [
                name
                for name, schema in schemes.items()
                if schema.get("type") == "http"
                and schema.get("scheme") == "basic"
            ]
            assert basic_names, schemes
            me_security = spec["paths"]["/me"]["get"]["security"]
            assert any(
                name in entry for entry in me_security for name in basic_names
            )


@pytest.mark.parametrize(
    "header_value",
    [
        "Basic",
        "Basic ",
        "Basic !!!not-valid-base64!!!",
        f"Basic {base64.b64encode(b'nocolon').decode('ascii')}",
        "Basic " + base64.b64encode(b"\xff\xfe:pass").decode("ascii"),
    ],
)
async def test_malformed_basic_header_reaches_beanie_auth_path(
    header_value: str,
) -> None:
    async with init(WebAccount, WebIdentifier, WebToken):
        auth = make_auth(
            tokens=TokenSettings(
                backends=[Backend(BasicTransport(), BasicStrategy())],
                policies={"web": Session()},
            )
        )
        await auth.register(
            identifiers={"username": "ann"}, password=PASSWORD, roles=[]
        )
        fa = FastAPIAuth(auth)
        app = FastAPI()
        add_beanie_error_handlers(app)

        @app.get("/me")
        async def me(
            user: Annotated[WebAccount, Depends(fa.current_user())],
        ) -> dict[str, str]:
            return {"id": str(user.id)}

        @app.get("/maybe")
        async def maybe(
            request: Request,
            user: Annotated[
                WebAccount | None, Depends(fa.current_user(optional=True))
            ],
        ) -> dict[str, bool]:
            return {
                "anonymous": user is None,
                "identified_ran": fa.identified_of(request) is not None,
            }

        async with client_for(app) as c:
            refused = await c.get(
                "/me", headers={"Authorization": header_value}
            )
            assert_error_detail(refused, 401, "unauthenticated")
            assert refused.headers["www-authenticate"] == "Basic"

            optional_reply = await c.get(
                "/maybe", headers={"Authorization": header_value}
            )
            assert optional_reply.status_code == 200, optional_reply.text
            assert optional_reply.json() == {
                "anonymous": True,
                "identified_ran": True,
            }


async def test_the_principal_is_found_once_for_two_dependencies() -> None:
    async with init(WebAccount, WebIdentifier, WebToken):
        strategy = CountingStrategy()
        auth = make_auth(
            tokens=TokenSettings(
                backends=[Backend(BearerTransport(), strategy)],
                policies={"key": Bearer()},
            )
        )
        ann = await auth.register(
            identifiers={"username": "ann"}, password=PASSWORD, roles=[]
        )
        issued = await auth.login(ann, policy="key")
        assert isinstance(issued, Issued)
        fa = FastAPIAuth(auth)
        current = fa.current_user()
        principal = fa.current_principal()
        app = FastAPI()
        add_beanie_error_handlers(app)

        @app.get("/both")
        async def both(
            user: Annotated[WebAccount, Depends(current)],
            who: Annotated[Any, Depends(principal)],
        ) -> dict[str, bool]:
            return {"same": who.user.id == user.id}

        async with client_for(app) as c:
            response = await c.get(
                "/both", headers={"Authorization": f"Bearer {issued.token}"}
            )
        assert response.status_code == 200
        assert response.json() == {"same": True}
        assert strategy.calls == 1


# -- OpenAPI and challenge -------------------------------------------------


async def test_openapi_describes_the_security_schemes(
    client: httpx2.AsyncClient,
) -> None:
    spec = (await client.get("/openapi.json")).json()
    schemes = spec["components"]["securitySchemes"]
    kinds = {
        (s["type"], s.get("scheme") or s.get("in")) for s in schemes.values()
    }
    assert ("apiKey", "cookie") in kinds
    assert ("http", "bearer") in kinds
    operation = spec["paths"]["/me-dep"]["get"]
    assert operation["security"]


async def test_public_routes_are_not_marked_secure(
    client: httpx2.AsyncClient,
) -> None:
    spec = (await client.get("/openapi.json")).json()
    assert "security" not in spec["paths"]["/auth/login"]["post"]


def test_every_known_transport_gives_its_own_scheme() -> None:
    auth = make_auth(
        tokens=TokenSettings(
            backends=[
                Backend(BasicTransport(), BasicStrategy()),
                Backend(
                    HeaderTransport("X-API-Key"),
                    TokenStrategy(),
                    credential_source="client",
                ),
                Backend(CookieTransport("sid"), SessionStrategy()),
                Backend(BearerTransport(), TokenStrategy()),
            ],
            policies={"web": Session()},
        )
    )
    found = schemes_of(auth)
    kinds = sorted(
        (value["type"], value.get("scheme") or value.get("in"))
        for value in found.values()
    )
    assert kinds == [
        ("apiKey", "cookie"),
        ("apiKey", "header"),
        ("http", "basic"),
        ("http", "bearer"),
    ]
    header = next(v for v in found.values() if v.get("in") == "header")
    assert header["name"] == "X-API-Key"


def test_an_unknown_transport_gives_no_scheme() -> None:
    auth = make_auth(
        tokens=TokenSettings(
            backends=[
                Backend(UnknownTransport(), TokenStrategy()),
                Backend(BearerTransport(), TokenStrategy()),
            ],
            policies={"web": Session()},
        )
    )
    found = schemes_of(auth)
    assert [(v["type"], v["scheme"]) for v in found.values()] == [
        ("http", "bearer")
    ]


def test_two_backends_with_one_transport_give_one_scheme() -> None:
    auth = make_auth(
        tokens=TokenSettings(
            backends=[
                Backend(BearerTransport(), TokenStrategy()),
                Backend(BearerTransport(), TokenStrategy(kinds=("api",))),
            ],
            policies={"web": Session()},
        )
    )
    assert len(schemes_of(auth)) == 1


@pytest.mark.parametrize(
    "backends,challenge",
    [
        ([Backend(BearerTransport(), TokenStrategy())], "Bearer"),
        (
            [
                Backend(BasicTransport(), BasicStrategy()),
                Backend(CookieTransport("sid"), SessionStrategy()),
            ],
            "Basic",
        ),
        ([Backend(CookieTransport("sid"), SessionStrategy())], "Session"),
    ],
)
def test_the_challenge_names_the_first_kind_of_credential(
    backends: list[Backend], challenge: str
) -> None:
    fa = FastAPIAuth(
        make_auth(
            tokens=TokenSettings(
                backends=backends, policies={"web": Session()}
            )
        )
    )
    assert fa.challenge() == challenge
    error = fa.unauthorized()
    assert error.status == 401
    assert error.beanie_code == "unauthenticated"
    assert error.message
    assert error.beanie_hint
    assert error.response_headers() == {"WWW-Authenticate": challenge}


# -- /me fields and logout edge cases --------------------------------------


async def test_me_shows_the_public_fields_only(
    client: httpx2.AsyncClient, ann: WebAccount
) -> None:
    await ann.set({"company": "Acme"})
    await web_login(client)
    body = (await client.get("/auth/me")).json()
    assert set(body) == {
        "id",
        "is_active",
        "roles",
        "created_at",
        "last_login",
    }


async def test_me_can_show_more_fields_when_asked(
    auth: Auth[WebAccount], ann: WebAccount
) -> None:
    await ann.set({"company": "Acme"})
    fa = FastAPIAuth(auth, public_fields=("company",))
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(), prefix="/auth")
    async with client_for(app) as c:
        await web_login(c)
        body = (await c.get("/auth/me")).json()
    assert body["company"] == "Acme"
    assert "password_hash" not in body


async def test_logout_ends_only_the_credential_that_identified_the_request(
    auth: Auth[WebAccount], ann: WebAccount
) -> None:
    async with client_for(make_app(auth)) as c:
        cookie = await auth.login(ann, policy="web")
        bearer = await auth.login(ann, policy="mobile")
        assert isinstance(cookie, Issued)
        assert isinstance(bearer, Issued)
        c.cookies.set("beanie_session", cookie.token)
        response = await c.post(
            "/auth/logout",
            headers={
                "authorization": f"Bearer {bearer.token}",
                "x-csrf-token": csrf_token(cookie.token),
            },
        )
    assert response.status_code == 204
    assert await auth.lookup(cookie.token) is None
    assert await auth.lookup(bearer.token) is not None


async def test_logout_ends_the_bearer_when_the_bearer_identified_the_request(
    auth: Auth[WebAccount], ann: WebAccount
) -> None:
    auth.backends.reverse()
    async with client_for(make_app(auth)) as c:
        cookie = await auth.login(ann, policy="web")
        bearer = await auth.login(ann, policy="mobile")
        assert isinstance(cookie, Issued)
        assert isinstance(bearer, Issued)
        c.cookies.set("beanie_session", cookie.token)
        response = await c.post(
            "/auth/logout",
            headers={
                "authorization": f"Bearer {bearer.token}",
                "x-csrf-token": csrf_token(cookie.token),
            },
        )
    assert response.status_code == 204
    assert await auth.lookup(bearer.token) is None
    assert await auth.lookup(cookie.token) is not None


async def test_logging_in_without_csrf_sets_only_the_session_cookie() -> None:
    async with init(WebAccount, WebIdentifier, WebToken):
        auth = make_auth()
        await auth.register(
            identifiers={"username": "ann"}, password=PASSWORD, roles=[]
        )
        app = FastAPI()
        add_beanie_error_handlers(app)
        app.include_router(
            FastAPIAuth(
                auth, browser_settings=BrowserSettings(csrf=False)
            ).router(),
            prefix="/auth",
        )
        async with client_for(app) as c:
            response = await c.post(
                "/auth/login", json={"identifier": "ann", "password": PASSWORD}
            )
        assert response.status_code == 204
        names = [
            cookie.split("=")[0]
            for cookie in response.headers.get_list("set-cookie")
        ]
        assert names == ["beanie_session"]


async def test_logout_of_nobody_is_204_and_clears_the_cookies() -> None:
    async with init(WebAccount, WebIdentifier, WebToken):
        auth = make_auth()
        app = FastAPI()
        add_beanie_error_handlers(app)
        app.include_router(FastAPIAuth(auth).router(), prefix="/auth")
        async with client_for(app) as c:
            response = await c.post("/auth/logout")
        assert response.status_code == 204
        cleared = response.headers.get_list("set-cookie")
        assert any(cookie.startswith("beanie_session=") for cookie in cleared)


async def test_logout_with_basic_credentials_is_204_and_revokes_no_session() -> (
    None
):
    """A Basic password is never handed to token logout, even if it happens to
    equal another user's live session token."""
    async with init(WebAccount, WebIdentifier, WebToken):
        auth = make_auth(
            tokens=TokenSettings(
                backends=[Backend(BasicTransport(), BasicStrategy())],
                policies={"web": Session()},
            )
        )
        bob = await auth.register(
            identifiers={"username": "bob"}, password=PASSWORD, roles=[]
        )
        issued = await auth.login(bob, policy="web")
        assert isinstance(issued, Issued)
        await auth.register(
            identifiers={"username": "ann"}, password=issued.token, roles=[]
        )
        app = FastAPI()
        add_beanie_error_handlers(app)
        app.include_router(FastAPIAuth(auth).router(), prefix="/auth")
        encoded = base64.b64encode(f"ann:{issued.token}".encode()).decode()
        async with client_for(app) as c:
            response = await c.post(
                "/auth/logout", headers={"Authorization": f"Basic {encoded}"}
            )
        assert response.status_code == 204
        assert await auth.lookup(issued.token) is not None


# -- explicit LoginRefused handling (password and MFA steps) ---------------


@pytest.mark.parametrize(
    "refuse_after_mfa", [False, True], ids=["password", "mfa"]
)
async def test_fastapi_maps_explicit_login_refusal_to_the_route_challenge(
    refuse_after_mfa: bool,
) -> None:
    login_body = {
        "identifier": "account@example.com",
        "password": "a fixture password",
    }
    async with init(WebAccount, WebIdentifier, WebToken, Factor, RecoveryCode):
        auth = RefusingLoginAuth(refuse_after_mfa=refuse_after_mfa)
        user = await auth.register(
            identifiers={"email": login_body["identifier"]},
            password=login_body["password"],
        )
        recovery_codes: list[str] = []
        if refuse_after_mfa:
            mfa = MFA(auth, issuer="Fixture")
            enrollment = await mfa.begin_totp(
                user, password=login_body["password"]
            )
            recovery_codes = await mfa.confirm_totp(
                user, totp_code_now(enrollment.secret)
            )

        app = FastAPI()
        add_beanie_error_handlers(app)
        app.include_router(FastAPIAuth(auth).router())

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(
                app=app, raise_app_exceptions=False
            ),
            base_url="https://test",
        ) as c:
            response = await c.post("/login", json=login_body)
            message, code = "wrong identifier or password", "bad_credentials"
            if refuse_after_mfa:
                assert response.status_code == 403
                assert response.json()["error"] == "mfa_required"
                assert "WWW-Authenticate" not in response.headers
                assert "Set-Cookie" not in response.headers
                response = await c.post(
                    "/login/mfa",
                    json={
                        "pending": response.json()["pending"],
                        "code": recovery_codes[0],
                    },
                )
                message = "wrong code or the pending login is over"
                code = "bad_second_step"

        assert user.id is not None
        assert auth.refused_users == [user.id]
        assert response.status_code == 401
        detail = response.json()["detail"]
        assert (detail["message"], detail["code"]) == (message, code)
        assert detail["hint"]
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert "Set-Cookie" not in response.headers
        assert await WebToken.find_all().count() == 0
        stored = await WebAccount.get(user.id)
        assert stored is not None
        assert stored.last_login is None
