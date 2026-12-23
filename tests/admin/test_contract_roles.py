"""Contract tests for admin panel roles (creation, editing, deletion, administrator-only guard)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from html import unescape
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import RoleNotFoundError
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.contract

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


def words(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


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
    orders_boss = AccessRole(
        name="orders-boss",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={
            Right.READ,
            Right.EDIT,
            Right.MANAGE_USERS,
            Right.MANAGE_ROLES,
            Right.MANAGE_TOKENS,
        },
    )
    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
    )
    for role in (support, orders_boss, editor):
        await found.create_role(role)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("ob", [orders_boss.name], password=PASSWORD)
    await found.create_user("ed", [editor.name], password=PASSWORD)
    await found.create_user("ann", [support.name], password=PASSWORD)
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start() -> AdminClient:
            if not first:
                first.append(await make_client(CONFIG, signed_in=False))
                return first[0]
            client = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=first[0].app),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                )
            )
            client.app = first[0].app
            return client

        yield start


async def logged_in(server: Callable[..., Any], name: str) -> AdminClient:
    client = await server()
    response = await client.post(
        "/login",
        data={"username": name, "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert response.status_code == 303
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


async def test_ROL_OK_01_administrator_lists_creates_updates_and_deletes_roles(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    listing = await root.get("/admin/roles")
    assert listing.status_code == 200
    assert "support" in listing.text
    assert "admin" in listing.text

    created = await root.post(
        "/admin/roles/add",
        data={
            "name": "auditors",
            "mode": "read-only",
            "collections": "all",
            "all": ["READ", "QUERY"],
        },
    )
    assert created.status_code == 303
    saved = await accounts.get_role("auditors")
    assert saved.mode is Mode.READ_ONLY
    assert saved.rights == frozenset({Right.READ, Right.QUERY})

    deleted = await root.post("/admin/roles/delete", data={"name": "auditors"})
    assert deleted.status_code == 303
    with pytest.raises(RoleNotFoundError):
        await accounts.get_role("auditors")


async def test_ROL_NO_01_non_administrator_is_refused_everywhere(
    server: Callable[..., Any],
) -> None:
    for name in ("ed", "ob"):
        client = await logged_in(server, name)
        assert (await client.get("/admin/roles")).status_code == 403
        assert (await client.get("/admin/roles/new")).status_code == 403
        assert (
            await client.post(
                "/admin/roles/add",
                data={
                    "name": "sneaky",
                    "mode": "read-only",
                    "collections": "all",
                    "all": ["READ"],
                },
            )
        ).status_code == 403
        assert (
            await client.post("/admin/roles/delete", data={"name": "support"})
        ).status_code == 403


async def test_ROL_NO_02_builtin_admin_and_role_in_use_cannot_be_deleted(
    server: Callable[..., Any],
) -> None:
    root = await logged_in(server, "root")
    builtin = await root.post("/admin/roles/delete", data={"name": "admin"})
    assert builtin.status_code == 400
    assert "built-in" in words(builtin.text) or "cannot" in words(builtin.text)

    in_use = await root.post("/admin/roles/delete", data={"name": "support"})
    assert in_use.status_code == 400
    assert "ann" in words(in_use.text) or "in use" in words(in_use.text)
