"""Who may come in and who may give what: the start key of a local panel and a person who manages users."""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import AsyncExitStack
from html import unescape
from typing import Any

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Group, Right, every_right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import (
    FULL_SET_IS_ADMIN,
    LAST_ADMINISTRATOR,
    Accounts,
)
from beanie.platform.admin import AdminConfig, create_admin_app
from tests.support.admin import LOCAL_COOKIE, SERVER_SECRET, AdminClient
from tests.support.admin_flow import another_browser, sign_in
from tests.support.database import init_on
from tests.support.servers import LOCALHOST

pytestmark = [pytest.mark.scenario, pytest.mark.e2e]

PASSWORD = "a long password"
NOT_HELD = "you cannot give or change rights that you do not hold yourself"


class Ledger(Document):
    title: str

    class Settings:
        name = "kr_ledgers"


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, Ledger, skip_indexes=True)
    return (Ledger,)


def words(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


async def test_adm_37_a_local_panel_without_a_key_makes_one_and_never_lets_in_an_empty_one(
    scratch_db: AsyncDatabase[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    # an empty key is the default: the panel makes a random key and prints it
    app = create_admin_app(AdminConfig(), database=scratch_db)
    printed = capsys.readouterr().err
    found = re.search(r"\?key=(\S+)", printed)
    assert found is not None, printed
    key = found.group(1)
    assert len(key) >= 43

    async with (
        LifespanManager(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Host": LOCALHOST},
        ) as client,
    ):
        assert (await client.get("/")).status_code == 401
        assert (await client.get("/", params={"key": ""})).status_code == 401
        empty_cookie = await client.get(
            "/", headers={"Cookie": f"{LOCAL_COOKIE}="}
        )
        assert empty_cookie.status_code == 401
        entered = await client.get("/", params={"key": key})
        assert entered.status_code == 303
        assert (await client.get("/")).status_code == 200

    # a key that was given is used as it is and is not printed
    given = "g" * 32
    explicit = create_admin_app(AdminConfig(key=given), database=scratch_db)
    assert given not in capsys.readouterr().err
    async with (
        LifespanManager(explicit),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=explicit),
            base_url="http://testserver",
            headers={"Host": LOCALHOST},
        ) as client,
    ):
        assert (await client.get("/", params={"key": key})).status_code == 401
        assert (
            await client.get("/", params={"key": given})
        ).status_code == 303


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    manager = AccessRole(
        name="manager",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=frozenset(
            {
                Right.READ,
                Right.QUERY,
                Right.CREATE,
                Right.EDIT,
                Right.DELETE,
                Right.MANAGE_USERS,
            }
        ),
    )
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    for role in (manager, viewer):
        await found.create_role(role)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("manager", [manager.name], password=PASSWORD)
    await found.create_user("viv", [viewer.name], password=PASSWORD)
    return found


async def test_adm_60_a_manager_of_users_cannot_rise_above_their_own_rights(
    make_client: Callable[..., Any], accounts: Accounts
) -> None:
    config = AdminConfig(
        run=RunMode.SERVER,
        secret=SERVER_SECRET,
        secure_cookies=False,
        notebook_logins={"any": False},
    )
    async with AsyncExitStack() as stack:
        first: AdminClient = await make_client(config, signed_in=False)
        await sign_in(first, "manager", PASSWORD, SERVER_SECRET)
        manager = first
        root = await stack.enter_async_context(another_browser(first))
        await sign_in(root, "root", PASSWORD, SERVER_SECRET)

        async def roles_of(name: str) -> tuple[str, ...]:
            user = await accounts.get_user(name)
            assert user is not None
            return user.roles

        # giving the administrator role, or touching a person with more
        # rights than the giver: 400 with the rule, nothing changed
        for path, data in (
            ("/admin/users/role", {"name": "viv", "role": "admin"}),
            (
                "/admin/users/add",
                {"name": "zed", "role": "admin", "password": PASSWORD},
            ),
            ("/admin/users/role", {"name": "root", "role": "viewer"}),
            (
                "/admin/users/password",
                {"name": "root", "password": "another long password"},
            ),
            ("/admin/users/delete", {"name": "root"}),
        ):
            refused = await manager.post(path, data=data)
            assert refused.status_code == 400, (path, data)
            assert NOT_HELD in words(refused.text), (path, data)
        assert await roles_of("viv") == ("viewer",)
        assert await roles_of("root") == ("admin",)
        assert await accounts.check_password("root", PASSWORD)
        assert "zed" not in [user.name for user in await accounts.users()]

        # nobody removes themselves
        own = await manager.post(
            "/admin/users/delete", data={"name": "manager"}
        )
        assert own.status_code == 400
        assert "you cannot remove yourself" in words(own.text)

        # the pages of roles and of the security log are for administrators
        assert (await manager.get("/admin/roles")).status_code == 403
        assert (await manager.get("/admin/security")).status_code == 403

        # an administrator may not make a role of the full set of rights, and
        # the last administrator who can sign in stays
        every = every_right()
        full = await root.post(
            "/admin/roles/add",
            data={
                "name": "everything",
                "mode": "full",
                "collections": "all",
                "all": [r.name for r in every if r.group is Group.DATA],
                "assistant": "on",
                "notebook": "on",
                "notebook_login": "any",
                "extra": [r.name for r in every if r.group is Group.ADMIN],
            },
        )
        assert full.status_code == 400
        assert FULL_SET_IS_ADMIN in words(full.text)
        demote = await root.post(
            "/admin/users/role", data={"name": "root", "role": "viewer"}
        )
        assert demote.status_code == 400
        assert LAST_ADMINISTRATOR in words(demote.text)
        assert await roles_of("root") == ("admin",)
