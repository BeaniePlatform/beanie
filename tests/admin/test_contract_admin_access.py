"""Contract tests for admin user and role page access: pages and actions require the right on GET and POST."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._rights import Right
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
ALL = {Right.READ, Right.QUERY}


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    users_only = AccessRole(
        name="users-only",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=ALL | {Right.MANAGE_USERS},
    )
    plain = AccessRole(
        name="plain",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.DELETE,
        },
    )
    editor = AccessRole(
        name="editor",
        mode=Mode.NO_DELETE,
        collections=Collections.ALL,
        rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
    )
    for role in (users_only, plain, editor):
        await found.create_role(role)
    await found.create_user("ann", [users_only.name], password=PASSWORD)
    await found.create_user("ed", [editor.name], password=PASSWORD)
    await found.create_user("pat", [plain.name], password=PASSWORD)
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


READ_PAGES = ["/admin/users", "/admin/roles", "/admin/roles/new"]
USER_ACTIONS = [
    ("/admin/users/add", {"name": "x", "role": "viewer"}),
    ("/admin/users/role", {"name": "ann", "role": "viewer"}),
    ("/admin/users/password", {"name": "ann", "password": "x" * 12}),
    ("/admin/users/delete", {"name": "ann"}),
]
ROLE_ACTIONS = [
    ("/admin/roles/add", {"name": "x"}),
    ("/admin/roles/preview", {"name": "x"}),
    ("/admin/roles/delete", {"name": "support"}),
]


@pytest.mark.parametrize("path", READ_PAGES)
async def test_an_editor_may_not_open_a_page_of_users_or_roles(
    server: Callable[..., Any], path: str
) -> None:
    ed = await logged_in(server, "ed")
    assert (await ed.get(path)).status_code == 403


@pytest.mark.parametrize("path,data", USER_ACTIONS + ROLE_ACTIONS)
async def test_an_editor_may_not_do_any_action_of_users_or_roles(
    server: Callable[..., Any],
    accounts: Accounts,
    path: str,
    data: dict[str, str],
) -> None:
    ed = await logged_in(server, "ed")
    assert (await ed.post(path, data=data)).status_code == 403
    assert {u.name for u in await accounts.users()} >= {"ann", "ed"}


async def test_a_refused_change_of_a_user_changes_nothing(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    ed = await logged_in(server, "ed")
    await ed.post("/admin/users/role", data={"name": "ann", "role": "plain"})
    await ed.post(
        "/admin/users/password",
        data={"name": "ann", "password": "another long password"},
    )
    ann = await accounts.get_user("ann")
    assert ann is not None
    assert ann.roles == ("users-only",)
    assert await logged_in(server, "ann")
