"""Scenario tests for admin server mode: login, sessions, roles, tokens, passwords, and administration."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pydantic import ConfigDict
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR, MongoThrottle
from beanie.auth._throttle import _AccountThrottleKey
from beanie.exceptions import AdminSettingsError
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    open_admin_client,
    person_id,
)
from tests.support.database import (
    dsn_with_database,
    init_on,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.scenario


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


class PaymentsRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "payments"


MODELS: tuple[type[Document], ...] = (
    OrdersRow,
    PaymentsRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)

USERS_TEXT = "You need the right Manage users."
ROLES_TEXT = "Only an administrator can create, change and delete roles."


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    support = AccessRole(
        name="support",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.QUERY},
    )
    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
    )
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY},
    )
    for role in (support, editor, viewer):
        await found.create_role(role)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("ann", [support.name], password=PASSWORD)
    await found.create_user("ed", [editor.name], password=PASSWORD)
    await scratch_db["payments"].insert_one({"amount": 1})
    await scratch_db["orders"].insert_one({"email": "x@y.z", "total": 3})
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start(**options: Any) -> AdminClient:
            if not first:
                client = await make_client(CONFIG, signed_in=False, **options)
                first.append(client)
                return client
            extra = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=first[0].app),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                    follow_redirects=False,
                )
            )
            extra.app = first[0].app
            return extra

        yield start


async def _sign_in(
    client: AdminClient,
    name: str,
    password: str = PASSWORD,
    target: str | None = None,
) -> httpx2.Response:
    data: dict[str, str] = {"username": name, "password": password}
    if target is not None:
        data["next"] = target
    return await client.post(
        "/login",
        data=data,
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )


async def _logged_in(server: Callable[..., Any], name: str) -> AdminClient:
    client: AdminClient = await server()
    response = await _sign_in(client, name)
    assert response.status_code == 303
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


async def _token_of(
    accounts: Accounts, name: str, token_name: str = "laptop"
) -> str:
    secret, _ = await accounts.create_token(name, token_name)
    assert await accounts.find_token(secret) is not None
    return secret


async def _small_role(
    accounts: Accounts, name: str, role: str, extras: list[Right]
) -> None:
    made = AccessRole(
        name=role,
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, *extras},
    )
    await accounts.create_role(made)
    await accounts.create_user(name, [made.name], password=PASSWORD)


async def _sign_in_as(
    server: Callable[..., Any],
    accounts: Accounts,
    name: str,
    role: str,
    extras: list[Right],
) -> AdminClient:
    await _small_role(accounts, name, role, extras)
    return await _logged_in(server, name)


async def _lose_role(accounts: Accounts, name: str) -> None:
    role = await accounts._models.role.find_one({"name": name})
    assert role is not None
    await role.delete()


# ------------------------------------------------------------------- the door


async def test_unauthenticated_page_redirects_api_returns_401_and_login_is_open(
    server: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await server()
    page = await client.get("/c/orders")
    assert page.status_code == 303
    assert page.headers["location"].startswith("/login?next=")
    assert (await client.get("/api/v1/status")).status_code == 401

    login = await client.get("/login")
    assert login.status_code == 200
    assert 'name="password"' in login.text
    assert "session-pill" not in login.text
    assert "full access" not in login.text
    assert "default-src 'self'" in login.headers["content-security-policy"]
    assert login.headers["cache-control"] == "no-store"
    assert (await client.get("/health")).status_code == 200

    css = (await client.get("/static/admin.css")).text
    assert ".panel label .input" in css
    rule = css[css.index(".panel label .input") :].split("}")[0]
    assert "display: block" in rule
    assert "width: 100%" in rule

    client.headers["Host"] = "admin.example.com"
    assert (await client.get("/login")).status_code == 200

    with pytest.raises(AdminSettingsError, match="needs a secret") as caught:
        create_admin_app(AdminConfig(run=RunMode.SERVER), database=scratch_db)
    assert "secret" in caught.value.beanie_hint


# ------------------------------------------------------------------- the login


async def test_login_sets_strict_cookie_and_rejects_bad_credentials_uniformly(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    client = await server()
    wrong_pw = await _sign_in(client, "ann", "not the password")
    wrong_user = await _sign_in(client, "nobody", PASSWORD)
    assert wrong_pw.status_code == wrong_user.status_code == 401
    assert "The name or the password is wrong." in wrong_pw.text
    assert "The name or the password is wrong." in wrong_user.text
    assert "set-cookie" not in wrong_pw.headers

    viewer = await accounts.get_role("viewer")
    await accounts.create_user("robot", [viewer.name])
    assert (await _sign_in(client, "robot", "")).status_code == 401

    good = await _sign_in(client, "ann")
    assert good.status_code == 303
    cookie = good.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    home = await client.get("/")
    assert home.status_code == 200
    assert "ann" in home.text


async def test_mongo_throttle_shares_lock_across_instances(
    server: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    limiter = MongoThrottle(scratch_db, per_user=3)
    client = await server(limiter=limiter)
    for _ in range(3):
        assert (
            await _sign_in(client, "ann", "wrong wrong")
        ).status_code == 401
    locked = await _sign_in(client, "ann", PASSWORD)
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) > 0
    assert "Too many" in locked.text

    other = MongoThrottle(scratch_db, per_user=3)
    row = await scratch_db["_beanie_login_throttle"].find_one(
        {"_id": {"$regex": "(^|:)user:"}}
    )
    assert row is not None
    key = (
        _AccountThrottleKey(row["user"]["account"])
        if isinstance(row["user"], dict)
        else row["user"]
    )
    assert await other.wait(key, "127.0.0.1") > 0
    assert await other.wait("somebody-else", "10.9.9.9") == 0


async def test_two_panels_on_one_database_share_the_failed_login_count(
    make_client: Callable[..., Any], accounts: Accounts
) -> None:
    first = await make_client(CONFIG, signed_in=False)
    second = await make_client(CONFIG, signed_in=False)
    for client, tries in ((first, 3), (second, 2)):
        for _ in range(tries):
            assert (
                await _sign_in(client, "ann", "wrong wrong")
            ).status_code == 401
    for client in (first, second):
        locked = await _sign_in(client, "ann", PASSWORD)
        assert locked.status_code == 429
        assert int(locked.headers["retry-after"]) > 0


async def test_two_panels_share_the_wrong_password_count_of_the_password_page(
    make_client: Callable[..., Any], accounts: Accounts
) -> None:
    clients = []
    for _ in range(2):
        client = await make_client(CONFIG, signed_in=False)
        assert (await _sign_in(client, "ed")).status_code == 303
        client.headers["x-csrf-token"] = csrf_from_html(
            (await client.get("/")).text
        )
        clients.append(client)
    bad = {"current": "wrong wrong wrong", "new": "x" * 14, "again": "x" * 14}
    for client, tries in ((clients[0], 3), (clients[1], 2)):
        for _ in range(tries):
            reply = await client.post("/account/password", data=bad)
            assert reply.status_code == 400
    locked = await clients[0].post("/account/password", data=bad)
    assert locked.status_code == 429


async def test_failed_logins_of_one_name_in_any_case_count_together(
    make_client: Callable[..., Any], accounts: Accounts
) -> None:
    client = await make_client(CONFIG, signed_in=False)
    for name, tries in (("ann", 3), ("ANN", 2)):
        for _ in range(tries):
            assert (
                await _sign_in(client, name, "wrong wrong")
            ).status_code == 401
    assert (await _sign_in(client, "Ann", PASSWORD)).status_code == 429
    assert (await _sign_in(client, "bob", "wrong wrong")).status_code == 401


async def test_login_and_logout_enforce_csrf_and_same_origin(
    server: Callable[..., Any],
) -> None:
    client = await server()
    data = {"username": "ann", "password": PASSWORD}
    assert (await client.post("/login", data=data)).status_code == 403
    cross = await client.post(
        "/login",
        data=data,
        headers={
            "x-csrf-token": login_csrf(SERVER_SECRET),
            "origin": "http://evil.example",
        },
    )
    assert cross.status_code == 403

    ed = await _logged_in(server, "ed")
    del ed.headers["x-csrf-token"]
    assert (await ed.post("/logout")).status_code == 403

    ann = await _logged_in(server, "ann")
    out = await ann.post("/logout")
    assert out.status_code == 303
    assert "Max-Age=0" in out.headers["set-cookie"]
    ann.cookies.clear()
    assert (await ann.get("/")).status_code == 303


@pytest.mark.parametrize(
    "target, expected",
    [
        ("/c/orders", "/c/orders"),
        ("//evil.example", "/"),
        ("https://evil.example", "/"),
        ("/\\evil.example", "/"),
        ("", "/"),
        ("/\t/evil.example", "/"),
        ("/\x00x", "/"),
        ("/" + "a" * 3000, "/"),
    ],
)
async def test_after_login_only_safe_internal_paths_are_followed(
    server: Callable[..., Any], target: str, expected: str
) -> None:
    client = await server()
    response = await _sign_in(client, "ann", target=target)
    assert response.headers["location"] == expected


# ------------------------------------------------------- roles limit the person


async def test_roles_limit_mode_collections_writes_and_apply_demotions_at_once(
    server: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    ann = await _logged_in(server, "ann")
    ed = await _logged_in(server, "ed")
    root = await _logged_in(server, "root")

    assert (await ann.get("/api/v1/status")).json()["mode"] == "read-only"
    assert (await ed.get("/api/v1/status")).json()["mode"] == "no-delete"

    assert "payments" not in (await ann.get("/")).text
    assert (await ann.get("/c/payments")).status_code == 404
    root_home = (await root.get("/")).text
    assert "payments" in root_home
    assert "/c/_beanie_admin" not in root_home

    order = await scratch_db["orders"].find_one({})
    assert order is not None
    denied_edit = await ann.post(
        "/c/orders/inline",
        json={
            "documents": [
                {
                    "id": str(order["_id"]),
                    "fields": [{"name": "total", "old": "3", "new": "99"}],
                }
            ]
        },
    )
    assert denied_edit.status_code == 403
    assert (
        "Change is not among the rights you hold" in denied_edit.json()["error"]
    )
    reloaded = await scratch_db["orders"].find_one({})
    assert reloaded is not None
    assert reloaded["total"] == 3

    demoted = await root.post(
        "/admin/users/role", data={"name": "ed", "role": "viewer"}
    )
    assert demoted.status_code == 303
    assert (await ed.get("/api/v1/status")).json()["mode"] == "read-only"


# ------------------------------------------------------------------- the tokens


async def test_token_creation_snippet_restrictions_and_revocation(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await _logged_in(server, "ed")
    ann = await _logged_in(server, "ann")

    created = await ed.post(
        "/account/tokens",
        data={
            "name": "laptop",
            "right": ["read", "aggregate"],
            "expires": "30d",
        },
    )
    assert created.status_code == 200
    match = re.search(r"bmcp_[A-Za-z0-9_-]+", created.text)
    assert match is not None
    secret = match.group(0)
    box = created.text.split('class="token-created"')[1].split(
        'class="token-split"'
    )[0]
    assert 'Token "laptop" created.' in box
    assert (
        "Copy it now. It is shown only once and cannot be read again." in box
    )
    assert 'data-copy="#token-secret"' in box
    assert "&#34;mcpServers&#34;" in box
    assert "Bearer bmcp_" in box
    assert secret in box
    assert "YOUR-MCP-SERVER" in created.text

    listing = await ed.get("/account/tokens")
    assert secret not in listing.text
    assert "laptop" in listing.text
    found = await accounts.find_token(secret)
    assert found is not None
    assert found.name == "ed"

    # Cannot exceed own role
    ann_page = await ann.get("/account/tokens")
    assert 'name="right" value="delete" disabled' in ann_page.text
    too_big = await ann.post(
        "/account/tokens",
        data={
            "name": "big",
            "way": "rights",
            "right": ["delete"],
            "expires": "30d",
        },
    )
    assert too_big.status_code == 400
    assert "bmcp_" not in too_big.text

    # Bad expiry or name
    assert (
        await ed.post(
            "/account/tokens",
            data={
                "name": "a",
                "right": ["read", "aggregate"],
                "expires": "tomorrow",
            },
        )
    ).status_code == 400
    assert (
        await ed.post(
            "/account/tokens",
            data={
                "name": "no spaces",
                "right": ["read", "aggregate"],
                "expires": "30d",
            },
        )
    ).status_code == 400

    # Only owner may revoke
    assert (
        await ann.post("/account/tokens/revoke", data={"name": "laptop"})
    ).status_code == 400
    assert len(await accounts.tokens("ed")) == 1
    assert (
        await ed.post("/account/tokens/revoke", data={"name": "laptop"})
    ).status_code == 303
    assert await accounts.tokens("ed") == []


async def test_token_snippet_uses_configured_mcp_url(
    make_client: Callable[..., Any], accounts: Accounts
) -> None:
    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
        mcp_url="https://mcp.example.com/mcp",
    )
    client = await make_client(config, signed_in=False)
    assert (await _sign_in(client, "ed")).status_code == 303
    client.headers["x-csrf-token"] = csrf_from_html(
        (await client.get("/")).text
    )
    html = (
        await client.post(
            "/account/tokens",
            data={
                "name": "cursor",
                "right": ["read", "aggregate"],
                "expires": "90d",
            },
        )
    ).text
    box = html.split('class="token-created"')[1].split('class="token-split"')[
        0
    ]
    assert "https://mcp.example.com/mcp" in box
    assert "YOUR-MCP-SERVER" not in box


# ---------------------------------------------------------------- the password


async def test_password_change_ends_other_sessions_and_handles_end_tokens_box(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    token_kept = await _token_of(accounts, "ed")
    first = await _logged_in(server, "ed")
    other = await server()
    await _sign_in(other, "ed")

    pw_page = (await first.get("/account/password")).text
    assert 'name="end_tokens"' in pw_page
    assert "checked" not in pw_page.split('name="end_tokens"')[1].split(">")[0]
    assert "API tokens end only with the box" in pw_page
    assert "after a suspected compromise" in pw_page

    # Bad password changes change nothing
    for form in (
        {"current": "wrong wrong wrong", "new": "x" * 14, "again": "x" * 14},
        {"current": PASSWORD, "new": "x" * 14, "again": "y" * 14},
        {"current": PASSWORD, "new": "short", "again": "short"},
    ):
        assert (
            await first.post("/account/password", data=form)
        ).status_code == 400

    # Good change without box keeps token, ends other session, keeps current
    changed = await first.post(
        "/account/password",
        data={
            "current": PASSWORD,
            "new": "another long password",
            "again": "another long password",
        },
    )
    assert changed.status_code == 303
    home_after = await first.get("/")
    assert home_after.status_code == 200
    first.headers["x-csrf-token"] = csrf_from_html(home_after.text)
    assert (await other.get("/")).status_code == 303
    assert await accounts.find_token(token_kept) is not None

    # Good change with box ends tokens
    with_box = await first.post(
        "/account/password",
        data={
            "current": "another long password",
            "new": "a third long password",
            "again": "a third long password",
            "end_tokens": "on",
        },
    )
    assert with_box.status_code == 303
    assert await accounts.find_token(token_kept) is None

    again = await server()
    assert (await _sign_in(again, "ed")).status_code == 401
    assert (
        await _sign_in(again, "ed", "a third long password")
    ).status_code == 303


async def test_password_page_throttling_does_not_lock_other_users_and_resets_on_success(
    server: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await server(limiter=MongoThrottle(scratch_db, per_user=3, per_address=2))
    client = await _logged_in(server, "ed")
    bad = {"current": "wrong wrong wrong", "new": "x" * 14, "again": "x" * 14}
    for _ in range(2):
        assert (
            await client.post("/account/password", data=bad)
        ).status_code == 400
    other = await server()
    assert (await _sign_in(other, "root")).status_code == 303

    new_pw = "n" * 14
    changed = await client.post(
        "/account/password",
        data={"current": PASSWORD, "new": new_pw, "again": new_pw},
    )
    assert changed.status_code == 303

    client2 = await server()
    assert (await _sign_in(client2, "ed", new_pw)).status_code == 303
    client2.headers["x-csrf-token"] = csrf_from_html(
        (await client2.get("/")).text
    )
    for _ in range(3):
        reply = await client2.post("/account/password", data=bad)
        assert reply.status_code == 400
    locked = await client2.post(
        "/account/password",
        data={"current": new_pw, "new": "z" * 14, "again": "z" * 14},
    )
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) > 0
    assert "Too many wrong attempts" in locked.text


async def test_admin_password_reset_and_end_tokens_defaults(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await _logged_in(server, "root")
    users_html = (await root.get("/admin/users")).text
    assert 'name="end_tokens"' in users_html
    assert "checked" in users_html.split('name="end_tokens"')[1].split(">")[0]
    assert 'name="end_tokens_shown"' in users_html
    assert "$argon2" not in users_html
    assert "$scrypt" not in users_html

    # Short password refused
    assert (
        await root.post(
            "/admin/users/password", data={"name": "ann", "password": "short"}
        )
    ).status_code == 400

    # Unticked box (with marker) keeps tokens
    kept_token = await _token_of(accounts, "ann")
    assert (
        await root.post(
            "/admin/users/password",
            data={
                "name": "ann",
                "password": "a brand new password",
                "end_tokens_shown": "1",
            },
        )
    ).status_code == 303
    assert await accounts.find_token(kept_token) is not None

    # No field at all (non-browser call) defaults to ending tokens
    assert (
        await root.post(
            "/admin/users/password",
            data={"name": "ann", "password": "second brand new pw"},
        )
    ).status_code == 303
    assert await accounts.find_token(kept_token) is None

    # Ticked box ends tokens
    t2 = await _token_of(accounts, "ann", "laptop-2")
    assert (
        await root.post(
            "/admin/users/password",
            data={
                "name": "ann",
                "password": "third brand new pass",
                "end_tokens": "on",
            },
        )
    ).status_code == 303
    assert await accounts.find_token(t2) is None

    # Programmatic Accounts.set_password keeps tokens unless end_tokens=True
    t3 = await _token_of(accounts, "ed")
    await accounts.set_password("ed", "yet another long password")
    assert await accounts.find_token(t3) is not None
    await accounts.set_password(
        "ed", "and yet another long one", end_tokens=True
    )
    assert await accounts.find_token(t3) is None


# ------------------------------------------------------------ users and roles


@pytest.mark.parametrize(
    "method, path, text",
    [
        ("get", "/admin/users", USERS_TEXT),
        ("post", "/admin/users/add", USERS_TEXT),
        ("post", "/admin/users/role", USERS_TEXT),
        ("post", "/admin/users/password", USERS_TEXT),
        ("post", "/admin/users/delete", USERS_TEXT),
        ("get", "/admin/roles", ROLES_TEXT),
        ("post", "/admin/roles/add", ROLES_TEXT),
        ("post", "/admin/roles/delete", ROLES_TEXT),
        ("get", "/admin/roles/new", ROLES_TEXT),
        ("post", "/admin/roles/preview", ROLES_TEXT),
    ],
)
async def test_403_on_users_and_roles_names_required_right(
    server: Callable[..., Any], method: str, path: str, text: str
) -> None:
    ed = await _logged_in(server, "ed")
    response = await getattr(ed, method)(
        path, **({"data": {"name": "x"}} if method == "post" else {})
    )
    assert response.status_code == 403
    assert text in response.text


async def test_admin_manages_users_roles_and_navigation(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await _logged_in(server, "root")
    ed = await _logged_in(server, "ed")

    # Navigation and top-bar user pill
    ed_html = (await ed.get("/account/tokens")).text
    assert ">Database query<" not in ed_html.split('class="sidebar"')[1].split("</nav>")[0]
    side = ed_html.split('id="side2"')[1].split("</aside>")[0]
    assert re.findall(r'class="nav-title">([^<]+)<', side) == [
        "Account",
        "Administration",
    ]
    assert "Needs the right Manage users, or to be an administrator." in side
    assert 'href="/admin/users"' not in ed_html.split('class="sidebar"')[1]
    assert 'class="nav-link nav-off"' in ed_html.split('class="sidebar"')[1]

    pill = ed_html.split('class="user-pill"')[1].split("</details>")[0]
    assert ">ed<" in pill
    assert 'class="role-badge">editor<' in pill
    assert 'class="avatar avatar-sm"' in pill

    root_side = (await root.get("/account/tokens")).text.split(
        'class="sidebar"'
    )[1]
    assert re.search(r'<a class="nav-link"[^>]*href="/admin/users"', root_side)

    # Create user, multi-role user, missing role error
    assert (
        await root.post(
            "/admin/users/add",
            data={
                "name": "newbie",
                "role": "viewer",
                "password": "newbie password",
            },
        )
    ).status_code == 303
    fresh = await server()
    assert (
        await _sign_in(fresh, "newbie", "newbie password")
    ).status_code == 303

    assert (
        await root.post(
            "/admin/users/add",
            data={
                "name": "kim",
                "role": ["viewer", "editor"],
                "password": PASSWORD + "!",
            },
        )
    ).status_code == 303
    kim = await accounts.get_user("kim")
    assert kim is not None
    assert kim.roles == ("viewer", "editor")

    assert (
        await root.post(
            "/admin/users/role",
            data={"name": "ed", "role": ["viewer", "admin"]},
        )
    ).status_code == 303
    ed_user = await accounts.get_user("ed")
    assert ed_user is not None
    assert ed_user.roles == ("viewer", "admin")

    no_role = await root.post(
        "/admin/users/add", data={"name": "norole", "password": PASSWORD + "!"}
    )
    assert no_role.status_code == 400
    assert "a person needs at least one role" in no_role.text
    assert "role names" in no_role.text

    # Last administrator protection (after demoting ed back)
    await root.post("/admin/users/role", data={"name": "ed", "role": "editor"})
    assert (
        await root.post("/admin/users/delete", data={"name": "root"})
    ).status_code == 400
    demote_root = await root.post(
        "/admin/users/role", data={"name": "root", "role": "viewer"}
    )
    assert demote_root.status_code == 400
    assert "last administrator" in demote_root.text

    # Deleted user is logged out
    ann = await _logged_in(server, "ann")
    assert (await ann.get("/")).status_code == 200
    assert (
        await root.post("/admin/users/delete", data={"name": "ann"})
    ).status_code == 303
    assert (await ann.get("/")).status_code == 303

    # Create, reject XSS, delete role, refuse deleting role in use
    assert (await root.get("/admin/roles")).status_code == 200
    new_role_page = await root.get("/admin/roles/new")
    assert new_role_page.status_code == 200
    assert "May make, change and remove roles" not in new_role_page.text

    assert (
        await root.post(
            "/admin/roles/add",
            data={
                "name": "auditor",
                "mode": "read-only",
                "collections": "all",
                "all": ["READ"],
            },
        )
    ).status_code == 303
    auditor = await accounts.get_role("auditor")
    assert auditor is not None
    assert Right.MANAGE_USERS not in auditor.rights
    assert (
        await root.post("/admin/roles/delete", data={"name": "auditor"})
    ).status_code == 303
    assert "auditor" not in {r.name for r in await accounts.roles()}

    xss = await root.post(
        "/admin/roles/add",
        data={
            "name": "<script>alert(1)</script>",
            "collections": "all",
            "all": ["READ"],
        },
    )
    assert xss.status_code == 400
    assert "<script>alert(1)</script>" not in xss.text

    in_use = await root.post("/admin/roles/delete", data={"name": "editor"})
    assert in_use.status_code == 400
    assert "ed" in in_use.text


async def test_audit_names_each_user_sharing_same_role(
    server: Callable[..., Any],
    accounts: Accounts,
    capsys: pytest.CaptureFixture[str],
) -> None:
    editor = await accounts.get_role("editor")
    await accounts.create_user("eve", [editor.name], password=PASSWORD)
    ed = await _logged_in(server, "ed")
    eve = await _logged_in(server, "eve")
    capsys.readouterr()

    await ed.get("/c/orders")
    await eve.get("/c/orders")
    await ed.get("/c/orders")

    err = capsys.readouterr().err
    users: list[str] = []
    for line in err.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (
            event.get("operation") == "find"
            and event.get("collection") == "orders"
        ):
            users.append(event["user"])
    ed_id = await person_id(ed, "ed")
    eve_id = await person_id(eve, "eve")
    assert users == [ed_id, eve_id, ed_id]


async def test_rights_separation_and_no_privilege_escalation(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    pam = await _sign_in_as(
        server, accounts, "pam", "users-only", [Right.MANAGE_USERS]
    )
    assert (await pam.get("/admin/users")).status_code == 200
    assert (await pam.get("/admin/roles")).status_code == 403
    assert ROLES_TEXT in (await pam.get("/admin/roles")).text
    assert 'href="/admin/users"' in (await pam.get("/")).text
    assert 'href="/admin/roles"' not in (await pam.get("/")).text

    # Manage users cannot escalate own role, create bigger user, reset admin pw, or alter/delete bigger user
    await pam.post("/admin/users/role", data={"name": "pam", "role": "editor"})
    pam_user = await accounts.get_user("pam")
    assert pam_user is not None
    assert pam_user.roles == ("users-only",)

    await pam.post(
        "/admin/users/add",
        data={"name": "mal", "role": "editor", "password": PASSWORD + "!"},
    )
    assert "mal" not in {u.name for u in await accounts.users()}

    await pam.post(
        "/admin/users/password",
        data={"name": "root", "password": "taken over, long enough"},
    )
    assert await accounts.sign_in("root", "taken over, long enough") is None

    await pam.post(
        "/admin/users/role", data={"name": "ed", "role": "users-only"}
    )
    ed_user = await accounts.get_user("ed")
    assert ed_user is not None
    assert ed_user.roles == ("editor",)

    await pam.post("/admin/users/delete", data={"name": "root"})
    assert "root" in {u.name for u in await accounts.users()}

    # Manage users CAN create a user with its own role or a subset role
    await pam.post(
        "/admin/users/add",
        data={"name": "kim", "role": "users-only", "password": PASSWORD + "!"},
    )
    assert "kim" in {u.name for u in await accounts.users()}

    # Manage roles alone opens neither roles nor users, nor can it escalate
    rob = await _sign_in_as(
        server, accounts, "rob", "roles-only", [Right.MANAGE_ROLES]
    )
    assert (await rob.get("/admin/roles")).status_code == 403
    assert (await rob.get("/admin/users")).status_code == 403
    await rob.post(
        "/admin/roles/add",
        data={
            "name": "roles-only",
            "collections": "all",
            "all": ["READ"],
            "admin": "on",
        },
    )
    rob_role = await accounts.get_role("roles-only")
    assert rob_role is not None
    assert rob_role != ADMINISTRATOR
    await rob.post("/admin/roles/delete", data={"name": "editor"})
    assert "editor" in {r.name for r in await accounts.roles()}

    # Manage users + Manage roles still cannot manage roles
    both = await _sign_in_as(
        server,
        accounts,
        "bob",
        "both",
        [Right.MANAGE_USERS, Right.MANAGE_ROLES],
    )
    assert (await both.get("/admin/users")).status_code == 200
    assert (await both.get("/admin/roles")).status_code == 403

    # Nearly-all rights is not administrator
    rights = {r for r in Right if r is not Right.ASSISTANT}
    nearly = AccessRole(
        name="nearly",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=rights,
        notebook_login="analysts",
    )
    await accounts.create_role(nearly)
    await accounts.create_user("nel", [nearly.name], password=PASSWORD)
    nel = await _logged_in(server, "nel")
    assert (await nel.get("/admin/roles")).status_code == 403

    # Approve right does not open users/roles; approvals page is hidden in Beta 1
    zed = await _sign_in_as(
        server, accounts, "zed", "approve-only", [Right.APPROVE_ACCOUNTS]
    )
    assert (await zed.get("/admin/approvals")).status_code == 404
    assert (await zed.get("/admin/users")).status_code == 403
    assert (await zed.get("/admin/roles")).status_code == 403


async def test_deleting_user_whose_role_is_gone_requires_administrator(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    pam = await _sign_in_as(
        server, accounts, "pam", "users-only", [Right.MANAGE_USERS]
    )
    support = await accounts.get_role("support")
    viewer = await accounts.get_role("viewer")
    await accounts.create_user("ghost1", [support.name])
    await accounts.create_user("ghost2", [viewer.name, support.name])
    await _lose_role(accounts, "support")

    refused = await pam.post("/admin/users/delete", data={"name": "ghost2"})
    assert refused.status_code == 400
    assert (
        "you cannot give or change rights that you do not hold" in refused.text
    )
    assert "ghost2" in {u.name for u in await accounts.users()}

    root = await _logged_in(server, "root")
    for ghost in ("ghost1", "ghost2"):
        assert (
            await root.post("/admin/users/delete", data={"name": ghost})
        ).status_code == 303
        assert ghost not in {u.name for u in await accounts.users()}


async def test_account_pages_return_503_when_database_fails() -> None:
    app_name = unique_app_name()
    db_name = unique_database_name("srv_down")
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(
        dsn_with_database(db_name, appName=app_name)
    )
    try:
        db = mongo[db_name]
        accts = Accounts(db)
        await accts._start(indexes=True)
        await accts.create_user(
            "root", [ADMINISTRATOR.name], password=PASSWORD
        )
        async with open_admin_client(
            db, config=CONFIG, signed_in=False
        ) as client:
            assert (await _sign_in(client, "root")).status_code == 303
            client.headers["x-csrf-token"] = csrf_from_html(
                (await client.get("/")).text
            )
            async with failpoint(
                mongo,
                data={
                    "failCommands": ["find", "findAndModify", "insert"],
                    "errorCode": 11600,
                    "appName": app_name,
                },
            ):
                for path in (
                    "/account/tokens",
                    "/admin/users",
                    "/admin/roles",
                ):
                    reply = await client.get(path)
                    assert reply.status_code == 503, (path, reply.text[:200])
                    assert (
                        "try again" in reply.text.lower()
                        or "cannot be reached" in reply.text
                    )
                attempt = await _sign_in(client, "root")
                assert attempt.status_code == 503
                assert (
                    "try again" in attempt.text.lower()
                    or "cannot be reached" in attempt.text
                )
    finally:
        await mongo.drop_database(db_name)
        await mongo.close()
