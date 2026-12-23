"""Starlette auth adapter: AuthenticationMiddleware backend, requires, CSRF, WebSocket origin, and error handlers."""

import asyncio
import functools
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from starlette.applications import Starlette
from starlette.authentication import AuthenticationError
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.types import Message
from starlette.websockets import WebSocket

import beanie.exceptions as errors
import beanie.fastapi
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    Auth,
    AuthResult,
    Backend,
    BasicStrategy,
    BasicTransport,
    BearerTransport,
    BrowserSettings,
    CookieTransport,
    HeaderTransport,
    Identifier,
    Identifiers,
    Issued,
    MFARealm,
    PasswordHasher,
    RightsSettings,
    Role,
    Session,
    SessionStrategy,
    Token,
    TokenLimit,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.csrf import csrf_token
from beanie.auth.starlette import (
    AuthUser,
    StarletteBackend,
    acan,
    add_beanie_error_handlers,
    on_error,
    requires,
)
from beanie.exceptions import AuthSetupError, CSRFError
from tests.support.database import init
from tests.support.process import IMPORT_BLOCKER, REPOSITORY

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
HOST = "app.example.test"
APP_ORIGIN = f"https://{HOST}"
UI_ORIGIN = "https://ui.example.test"


class StarletteAccount(User):
    company: str | None = None


class StarletteIdentifier(Identifier):
    pass


class StarletteToken(Token):
    pass


def make_auth(**extra: Any) -> Auth[StarletteAccount]:
    options: dict[str, Any] = {
        "hasher": PasswordHasher(scrypt_n=2**12),
        "rights": RightsSettings(
            roles=[
                Role(name="viewer", rights={Right.READ}),
                Role(
                    name="editor",
                    rights={Right.READ, Right.EDIT, Right.DELETE},
                ),
            ]
        ),
    }
    options.update(extra)
    options.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=StarletteAccount,
        identifier_model=StarletteIdentifier,
        token_model=StarletteToken,
        identifiers=[Identifiers.email(), Identifiers.username()],
        **options,
    )


def make_app(
    auth: Auth[StarletteAccount],
    *,
    on_auth_error: Callable[[HTTPConnection, Exception], Response] = on_error,
    **backend_options: Any,
) -> Starlette:
    def who(request: Request) -> Response:
        user = request.user
        return JSONResponse(
            {
                "authenticated": user.is_authenticated,
                "name": user.display_name,
                "company": (
                    user.user.company if user.is_authenticated else None
                ),
                "method": getattr(request.auth, "method", None),
            }
        )

    @requires(Right.EDIT)
    def update(request: Request) -> Response:
        return JSONResponse({"ok": True, "id": request.user.identity})

    @requires(Right.EDIT, redirect="login")
    def update_page(request: Request) -> Response:
        return JSONResponse({"ok": True})

    @requires(Right.READ)
    def sync_read(request: Request) -> Response:
        return JSONResponse({"sync": True})

    async def maybe_delete(request: Request) -> Response:
        allowed = await acan(request, Right.DELETE)
        return JSONResponse({"allowed": allowed})

    def login_page(request: Request) -> Response:
        return JSONResponse({"login": True})

    def make_post(request: Request) -> Response:
        return JSONResponse({"posted": True})

    routes = [
        Route("/who", who),
        Route("/update", update, methods=["GET", "POST"]),
        Route("/page", update_page),
        Route("/sync", sync_read),
        Route("/maybe-delete", maybe_delete),
        Route("/login", login_page, name="login"),
        Route("/posts", make_post, methods=["POST"]),
    ]
    app = Starlette(
        routes=routes,
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth, **backend_options),
                on_error=on_auth_error,
            )
        ],
    )
    add_beanie_error_handlers(app)
    return app


def client_for(app: Starlette) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://test"
    )


async def bearer(
    auth: Auth[StarletteAccount],
    user: StarletteAccount,
    policy: str = "api",
    **kwargs: Any,
) -> dict[str, str]:
    issued = await auth.login(user, policy=policy, **kwargs)
    assert isinstance(issued, Issued)
    return {"authorization": f"Bearer {issued.token}"}


def websocket_connection(headers: list[tuple[bytes, bytes]]) -> HTTPConnection:
    return HTTPConnection(
        {
            "type": "websocket",
            "scheme": "wss",
            "server": (HOST, 443),
            "path": "/socket",
            "query_string": b"",
            "headers": [(b"host", HOST.encode()), *headers],
        }
    )


@pytest.fixture
async def auth():
    async with init(StarletteAccount, StarletteIdentifier, StarletteToken):
        yield make_auth()


@pytest.fixture
async def ann(auth: Auth[StarletteAccount]) -> StarletteAccount:
    return await auth.register(
        identifiers={"email": "ann@example.com", "username": "ann"},
        password=PASSWORD,
        roles=["editor"],
        company="Acme",
    )


@pytest.fixture
async def bob(auth: Auth[StarletteAccount]) -> StarletteAccount:
    return await auth.register(
        identifiers={"email": "bob@example.com", "username": "bob"},
        password=PASSWORD,
        roles=["viewer"],
    )


# -- identification and AuthUser -------------------------------------------


async def test_nobody_is_an_unauthenticated_user(
    auth: Auth[StarletteAccount],
) -> None:
    async with client_for(make_app(auth)) as client:
        reply = await client.get("/who")
    assert reply.json()["authenticated"] is False


async def test_a_bearer_token_gives_the_user(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    headers = await bearer(auth, ann)
    async with client_for(make_app(auth)) as client:
        reply = await client.get("/who", headers=headers)
    body = reply.json()
    assert body["authenticated"] is True
    assert body["company"] == "Acme"
    assert body["method"] == "api"


async def test_a_session_cookie_gives_the_user(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    async with client_for(make_app(auth)) as client:
        client.cookies.set("beanie_session", issued.token)
        reply = await client.get("/who")
    assert reply.json()["authenticated"] is True
    assert reply.json()["method"] == "session"


async def test_a_wrong_token_is_refused_with_a_challenge(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    async with client_for(make_app(auth)) as client:
        reply = await client.get(
            "/who", headers={"authorization": "Bearer bna_" + "x" * 43}
        )
    assert reply.status_code == 401
    assert "Bearer" in reply.headers["www-authenticate"]


async def test_the_token_of_an_inactive_user_is_refused(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    headers = await bearer(auth, ann)
    await ann.set({StarletteAccount.is_active: False})
    async with client_for(make_app(auth)) as client:
        reply = await client.get("/who", headers=headers)
    assert reply.status_code == 401


def test_auth_user_wraps_the_document_without_forwarding_attributes() -> None:
    account = StarletteAccount(company="Acme", password_hash="scrypt$secret")
    user = AuthUser(
        AuthResult(user=account, limit=None, token=None, method="session"),
        name_of=lambda u: "Ann",
    )
    assert user.is_authenticated is True
    assert user.display_name == "Ann"
    assert user.user is account
    assert user.principal.user is account
    assert user.user.company == "Acme"
    assert not hasattr(user, "__wrapped__")
    for name in ("company", "is_active", "password_hash", "save"):
        with pytest.raises(AttributeError):
            getattr(user, name)


async def test_the_name_can_be_chosen(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    headers = await bearer(auth, ann)
    app = make_app(auth, name_of=lambda user: user.company)
    async with client_for(app) as client:
        reply = await client.get("/who", headers=headers)
    assert reply.json()["name"] == "Acme"


# -- requires --------------------------------------------------------------


async def test_requires_lets_a_person_with_the_right_in(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    headers = await bearer(auth, ann)
    async with client_for(make_app(auth)) as client:
        reply = await client.get("/update", headers=headers)
    assert reply.status_code == 200
    assert reply.json()["id"] == str(ann.id)


async def test_requires_is_401_for_nobody_and_403_for_the_wrong_person(
    auth: Auth[StarletteAccount], ann: StarletteAccount, bob: StarletteAccount
) -> None:
    async with client_for(make_app(auth)) as client:
        nobody = await client.get("/update")
        wrong = await client.get("/update", headers=await bearer(auth, bob))
    assert nobody.status_code == 401
    assert wrong.status_code == 403


async def test_requires_can_redirect_a_page_to_the_login_and_keep_query(
    auth: Auth[StarletteAccount],
) -> None:
    async with client_for(make_app(auth)) as client:
        reply = await client.get("/page?tag=one&tag=two&q=a%2Bb")
    assert reply.status_code == 303
    location = urlsplit(reply.headers["location"])
    assert location.path == "/login"
    assert parse_qs(location.query) == {
        "next": ["/page?tag=one&tag=two&q=a%2Bb"]
    }


def test_requires_names_the_request_parameter_for_websocket_handlers() -> None:
    async def page(websocket: WebSocket) -> None:
        await websocket.close()

    with pytest.raises(
        AuthSetupError, match="parameter named request"
    ) as caught:
        requires(Right.READ)(page)
    assert caught.value.beanie_hint
    assert "WebSocket" in caught.value.beanie_hint


def test_requires_rejects_handler_without_request_parameter() -> None:
    with pytest.raises(
        AuthSetupError, match="parameter named request"
    ) as caught:

        @requires(Right.EDIT)
        def handler(user: StarletteAccount) -> str:
            return "never"

    assert caught.value.beanie_hint
    assert "parameter named request" in caught.value.beanie_hint


async def test_requires_reports_a_missing_login_route() -> None:
    @requires(Right.READ, redirect="missing_login")
    def page(request: Request) -> Response:
        return JSONResponse({})

    async with client_for(Starlette(routes=[Route("/page", page)])) as client:
        with pytest.raises(AuthSetupError, match="missing_login") as caught:
            await client.get("/page")
    assert caught.value.beanie_hint
    assert "route name" in caught.value.beanie_hint


async def test_requires_works_on_a_plain_function(
    auth: Auth[StarletteAccount], bob: StarletteAccount
) -> None:
    async with client_for(make_app(auth)) as client:
        reply = await client.get("/sync", headers=await bearer(auth, bob))
    assert reply.json() == {"sync": True}


async def test_the_scopes_of_a_token_only_narrow(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    narrow = await bearer(
        auth,
        ann,
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
    )
    async with client_for(make_app(auth)) as client:
        reply = await client.get("/update", headers=narrow)
    assert reply.status_code == 403


async def test_can_asks_the_core_inside_a_handler(
    auth: Auth[StarletteAccount], ann: StarletteAccount, bob: StarletteAccount
) -> None:
    async with client_for(make_app(auth)) as client:
        for user, expected in ((ann, True), (bob, False)):
            reply = await client.get(
                "/maybe-delete", headers=await bearer(auth, user)
            )
            assert reply.json() == {"allowed": expected}
        nobody = await client.get("/maybe-delete")
    assert nobody.json() == {"allowed": False}


async def test_a_sync_handler_runs_in_a_thread_not_in_the_event_loop(
    auth: Auth[StarletteAccount], bob: StarletteAccount
) -> None:
    seen: dict[str, int] = {}

    @requires(Right.READ)
    def slow(request: Request) -> Response:
        seen["thread"] = threading.get_ident()
        return JSONResponse({"ok": True})

    app = Starlette(
        routes=[Route("/slow", slow)],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth),
                on_error=on_error,
            )
        ],
    )
    add_beanie_error_handlers(app)
    async with client_for(app) as client:
        reply = await client.get("/slow", headers=await bearer(auth, bob))
    assert reply.status_code == 200
    assert seen["thread"] != threading.get_ident()


async def test_a_callable_object_and_a_partial_of_async_handlers_are_awaited(
    auth: Auth[StarletteAccount], bob: StarletteAccount
) -> None:
    class Page:
        async def __call__(self, request: Request) -> Response:
            return JSONResponse({"object": True})

    async def with_default(request: Request, extra: int) -> Response:
        await asyncio.sleep(0)
        return JSONResponse({"extra": extra})

    guarded_object = requires(Right.READ)(Page())
    guarded_partial = requires(Right.READ)(
        functools.partial(with_default, extra=7)
    )
    app = Starlette(
        routes=[
            Route("/object", guarded_object),
            Route("/partial", guarded_partial),
        ],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth),
                on_error=on_error,
            )
        ],
    )
    add_beanie_error_handlers(app)
    headers = await bearer(auth, bob)
    async with client_for(app) as client:
        first = await client.get("/object", headers=headers)
        second = await client.get("/partial", headers=headers)
    assert first.json() == {"object": True}
    assert second.json() == {"extra": 7}


def test_a_guarded_handler_called_without_its_request_is_a_clear_error() -> (
    None
):
    @requires(Right.READ)
    def page(request: Request) -> None:
        return None

    with pytest.raises(AuthSetupError, match="request") as caught:
        asyncio.run(page())
    assert caught.value.beanie_hint
    assert "parameter named request" in caught.value.beanie_hint


async def test_requires_finds_the_request_by_name_in_keywords(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    @requires(Right.EDIT)
    def handler(request: Request) -> str:
        return "done"

    issued = await auth.login(ann, policy="api")
    assert isinstance(issued, Issued)
    credentials, user = await StarletteBackend(auth).authenticate(
        Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/x",
                "headers": [
                    (b"authorization", f"Bearer {issued.token}".encode())
                ],
            }
        )
    )
    req = Request(
        {
            "type": "http",
            "headers": [],
            "auth": credentials,
            "user": user,
        }
    )
    assert await handler(request=req) == "done"
    assert await handler(req) == "done"


# -- CSRF and same-origin --------------------------------------------------


async def test_a_change_with_a_session_cookie_needs_the_csrf_header(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    async with client_for(make_app(auth)) as client:
        client.cookies.set("beanie_session", issued.token)
        without = await client.post("/posts")
        wrong = await client.post("/posts", headers={"x-csrf-token": "nope"})
        right = await client.post(
            "/posts", headers={"x-csrf-token": csrf_token(issued.token)}
        )
        reading = await client.get("/who")
    assert without.status_code == 403
    assert wrong.status_code == 403
    assert right.status_code == 200
    assert reading.status_code == 200


async def test_a_bearer_token_needs_no_csrf_header(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    headers = await bearer(auth, ann)
    async with client_for(make_app(auth)) as client:
        reply = await client.post("/posts", headers=headers)
    assert reply.status_code == 200


async def test_csrf_can_be_turned_off(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    async with client_for(
        make_app(auth, browser_settings=BrowserSettings(csrf=False))
    ) as client:
        client.cookies.set("beanie_session", issued.token)
        reply = await client.post("/posts")
    assert reply.status_code == 200


async def test_a_session_in_a_header_needs_no_csrf_token() -> None:
    async with init(StarletteAccount, StarletteIdentifier, StarletteToken):
        auth = make_auth(
            tokens=TokenSettings(
                policies={"web": Session()},
                backends=[
                    Backend(BearerTransport(), TokenStrategy()),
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
        async with client_for(make_app(auth)) as client:
            by_header = await client.post(
                "/posts", headers={"X-Session": issued.token}
            )
            assert by_header.status_code == 200
            client.cookies.set("sid", issued.token)
            refused = await client.post("/posts")
            assert refused.status_code == 403
            allowed = await client.post(
                "/posts", headers={"X-CSRF-Token": csrf_token(issued.token)}
            )
            assert allowed.status_code == 200


def test_on_error_is_403_for_csrf_and_401_for_the_rest() -> None:
    dummy_conn = HTTPConnection({"type": "http", "headers": []})
    assert on_error(dummy_conn, CSRFError("x")).status_code == 403
    assert on_error(dummy_conn, AuthenticationError("x")).status_code == 401


def test_on_error_scrubs_secrets_uris_and_truncates_plain_text() -> None:
    dummy_conn = HTTPConnection({"type": "http", "headers": []})
    scheme = "mongodb" + "://"
    leaky = AuthenticationError(
        f"failed at {scheme}user:secret@db.internal/prod "
        "with sk-1234567890abcdefghij and <script>alert(1)</script>"
    )
    response = on_error(dummy_conn, leaky)
    assert response.status_code == 401
    assert response.media_type == "text/plain"
    body = bytes(response.body).decode()
    assert "user:secret" not in body
    assert "db.internal" not in body
    assert scheme not in body
    assert "sk-1234567890abcdefghij" not in body
    assert (
        body
        == "failed at <redacted-uri> with [key] and <script>alert(1)</script>"
    )

    srv_scheme = "mongodb+srv" + "://"
    srv_response = on_error(
        dummy_conn,
        AuthenticationError(
            f"cannot reach {srv_scheme}app:pw@cluster.example/db"
        ),
    )
    assert srv_response.status_code == 401
    assert srv_response.media_type == "text/plain"
    assert bytes(srv_response.body).decode() == "cannot reach <redacted-uri>"

    oversized = on_error(dummy_conn, AuthenticationError("x" * 2000))
    assert oversized.status_code == 401
    assert oversized.media_type == "text/plain"
    oversized_body = bytes(oversized.body).decode()
    assert len(oversized_body) == 500
    assert oversized_body == "x" * 497 + "..."

    normal = on_error(dummy_conn, AuthenticationError("invalid credentials"))
    assert normal.status_code == 401
    assert normal.media_type == "text/plain"
    assert bytes(normal.body).decode() == "invalid credentials"


async def test_a_refused_origin_raises_csrf_and_authentication_error_and_returns_403() -> (
    None
):
    async with init(StarletteAccount, StarletteIdentifier, StarletteToken):
        auth = make_auth(
            tokens=TokenSettings(
                backends=[Backend(BasicTransport(), BasicStrategy())]
            )
        )
        await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        rejected: list[Exception] = []

        def record_error(conn: HTTPConnection, error: Exception) -> Response:
            rejected.append(error)
            return on_error(conn, error)

        transport = httpx2.ASGITransport(
            app=make_app(auth, on_auth_error=record_error),
            raise_app_exceptions=False,
        )
        async with httpx2.AsyncClient(
            transport=transport,
            base_url="https://test",
            auth=httpx2.BasicAuth("ann@example.com", PASSWORD),
        ) as client:
            response = await client.post(
                "/posts", headers={"Origin": "https://unlisted.example.test"}
            )

        assert response.status_code == 403
        assert response.json()["detail"]["message"] == (
            "this request does not come from your own page"
        )
        assert response.json()["detail"]["code"] == "csrf"
        [error] = rejected
        assert isinstance(error, CSRFError)
        assert isinstance(error, AuthenticationError)
        assert (
            error.beanie_hint
            == "Send the request from your application's own origin."
        )


# -- WebSocket origin checking ---------------------------------------------


@pytest.mark.parametrize(
    "origins, fetch_site",
    [
        pytest.param((), None, id="missing"),
        pytest.param((), "same-origin", id="missing-with-fetch-metadata"),
        pytest.param(("",), None, id="empty"),
        pytest.param(("null",), None, id="opaque"),
        pytest.param((f"{UI_ORIGIN}/account",), None, id="path"),
        pytest.param((f"{UI_ORIGIN}#",), None, id="fragment"),
        pytest.param((f"http://{HOST}",), None, id="different-scheme"),
        pytest.param((f"{APP_ORIGIN}:8443",), None, id="different-port"),
        pytest.param(("https://other.example.test",), None, id="unlisted"),
        pytest.param(
            ("https://preview.ui.example.test",), None, id="subdomain"
        ),
        pytest.param((APP_ORIGIN, UI_ORIGIN), None, id="multiple-origins"),
    ],
)
async def test_cookie_websocket_requires_one_accepted_origin(
    auth: Auth[StarletteAccount],
    ann: StarletteAccount,
    origins: tuple[str, ...],
    fetch_site: str | None,
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    cookie = (b"cookie", f"{auth.cookie_name}={issued.token}".encode())
    backend = StarletteBackend(
        auth,
        browser_settings=BrowserSettings(allowed_origins=(UI_ORIGIN,)),
    )

    own = websocket_connection([cookie, (b"origin", APP_ORIGIN.encode())])
    _, authenticated = await backend.authenticate(own)
    assert authenticated.identity == str(ann.id)

    owned_ui = websocket_connection(
        [
            cookie,
            (b"origin", UI_ORIGIN.encode()),
            (b"sec-fetch-site", b"cross-site"),
        ]
    )
    _, authenticated = await backend.authenticate(owned_ui)
    assert authenticated.identity == str(ann.id)

    headers = [cookie, *((b"origin", origin.encode()) for origin in origins)]
    if fetch_site is not None:
        headers.append((b"sec-fetch-site", fetch_site.encode()))
    with pytest.raises(CSRFError, match="origin") as rejected:
        await backend.authenticate(websocket_connection(headers))
    assert rejected.value.beanie_hint


async def test_cookie_websocket_origin_check_is_independent_of_http_csrf(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    cookie = (b"cookie", f"{auth.cookie_name}={issued.token}".encode())
    backend = StarletteBackend(
        auth, browser_settings=BrowserSettings(csrf=False)
    )
    with pytest.raises(CSRFError, match="origin"):
        await backend.authenticate(websocket_connection([cookie]))


async def test_cookie_websocket_can_explicitly_opt_out_of_origin_checking(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    cookie = (b"cookie", f"{auth.cookie_name}={issued.token}".encode())
    backend = StarletteBackend(
        auth, browser_settings=BrowserSettings(same_origin=False)
    )
    _, authenticated = await backend.authenticate(
        websocket_connection([cookie])
    )
    assert authenticated.identity == str(ann.id)


async def test_bearer_websocket_can_connect_without_an_origin(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    issued = await auth.login(ann, policy="api")
    assert isinstance(issued, Issued)
    headers = [
        (b"authorization", f"Bearer {issued.token}".encode()),
        (b"cookie", b"display=compact"),
    ]
    _, authenticated = await StarletteBackend(auth).authenticate(
        websocket_connection(headers)
    )
    assert authenticated.identity == str(ann.id)


async def test_starlette_middleware_requires_an_origin_for_cookie_websockets(
    auth: Auth[StarletteAccount], ann: StarletteAccount
) -> None:
    issued = await auth.login(ann, policy="web")
    assert isinstance(issued, Issued)
    cookie = (b"cookie", f"{auth.cookie_name}={issued.token}".encode())

    async def socket_endpoint(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_text(socket.user.identity)
        await socket.close()

    app = Starlette(
        routes=[WebSocketRoute("/socket", socket_endpoint)],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth),
                on_error=on_error,
            )
        ],
    )
    add_beanie_error_handlers(app)

    async def handshake(headers: list[tuple[bytes, bytes]]) -> list[Message]:
        messages: list[Message] = []

        async def receive() -> Message:
            await asyncio.sleep(0)
            return {"type": "websocket.connect"}

        async def send(message: Message) -> None:
            await asyncio.sleep(0)
            messages.append(message)

        scope = websocket_connection([cookie, *headers]).scope
        await app(scope, receive, send)
        return messages

    accepted = await handshake([(b"origin", APP_ORIGIN.encode())])
    assert [message["type"] for message in accepted] == [
        "websocket.accept",
        "websocket.send",
        "websocket.close",
    ]
    assert accepted[1]["text"] == str(ann.id)

    refused = await handshake([])
    assert [message["type"] for message in refused] == ["websocket.close"]


# -- error handler ownership and framework isolation -----------------------


def test_the_fastapi_name_is_the_function_of_the_starlette_path() -> None:
    assert (
        beanie.fastapi.add_beanie_error_handlers is add_beanie_error_handlers
    )


@pytest.mark.parametrize(
    "error, status, code, header",
    [
        (
            errors.TooManyAttemptsError(3),
            429,
            "too_many_attempts",
            ("retry-after", "3"),
        ),
        (
            errors.UnauthenticatedError("Bearer"),
            401,
            "unauthenticated",
            ("www-authenticate", "Bearer"),
        ),
        (
            errors.JWKSUnavailableError("words 1", retry_after=2.0),
            503,
            "jwks_unavailable",
            ("retry-after", "2"),
        ),
        (
            errors.RevisionConflictError(
                "words 2", hint="Reload the document and retry."
            ),
            409,
            "revision_conflict",
            None,
        ),
        (errors.AuthSetupError("words 3"), 500, "auth_setup", None),
    ],
)
async def test_a_starlette_only_app_answers_with_the_body_status_and_headers(
    error: Exception,
    status: int,
    code: str,
    header: tuple[str, str] | None,
) -> None:
    def boom(request: Request) -> Response:
        raise error

    app = Starlette(routes=[Route("/boom", boom)])
    add_beanie_error_handlers(app)
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx2.AsyncClient(
        transport=transport, base_url="https://test"
    ) as client:
        response = await client.get("/boom")
    assert response.status_code == status
    detail = response.json()["detail"]
    assert set(detail) == {"message", "hint", "code"}
    assert detail["code"] == code
    assert detail["message"]
    assert detail["hint"]
    if header is not None:
        assert response.headers[header[0]] == header[1]
    if status in (401, 429, 500, 503):
        assert "words" not in response.text


def test_the_starlette_path_imports_without_fastapi() -> None:
    code = (
        "import importlib.abc, sys\nBLOCKED = {'fastapi'}\n"
        + IMPORT_BLOCKER
        + "from starlette.applications import Starlette\n"
        "from beanie.auth.starlette import add_beanie_error_handlers\n"
        "add_beanie_error_handlers(Starlette())\n"
        "print('ok', 'fastapi' in sys.modules)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "ok False"


def test_the_web_package_imports_no_web_framework() -> None:
    code = (
        "import sys\n"
        "import beanie.web\n"
        "print([m for m in ('starlette', 'fastapi') if m in sys.modules])\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"
