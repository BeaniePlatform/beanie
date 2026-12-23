"""Feature tests requiring notebook_login in the admin role form and template."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._rights import Group, Right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import (
    AccessRole,
    Collections,
    Effective,
    Principal,
    RunMode,
)
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._role_form import check, parse
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
LOGINS = {"analysts": False, "ops": True}
ALL_DATA = tuple(r for r in Right if r.group is Group.DATA)
ADMIN_RIGHTS = tuple(r for r in Right if r.group.value == "administration")
CONFIG = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=False,
    notebook_logins=LOGINS,
)


class FormFields(dict[str, Any]):
    """Form mapping implementing getlist for role_form.parse."""

    def getlist(self, key: str) -> list[Any]:
        value = self.get(key, [])
        return value if isinstance(value, list) else [value]


def local_owner() -> Effective:
    return Principal.owner().effective


def role_form_data(**more: Any) -> dict[str, Any]:
    return {
        "name": "nb-admin",
        "mode": "full",
        "collections": "all",
        "all": [r.name for r in ALL_DATA],
        "assistant": "on",
        "extra": [
            r.name for r in ADMIN_RIGHTS if r is not Right.APPROVE_ACCOUNTS
        ],
        "notebook": "on",
        **more,
    }


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    nb_admin = AccessRole(
        name="nb-admin",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=frozenset(ALL_DATA)
        | frozenset(r for r in ADMIN_RIGHTS if r is not Right.APPROVE_ACCOUNTS)
        | {Right.ASSISTANT, Right.NOTEBOOK},
        notebook_login="ops",
    )
    await found.create_role(nb_admin)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    return found


@pytest.fixture
async def root_client(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[AdminClient]:
    async with AsyncExitStack() as stack:
        made = await make_client(CONFIG, signed_in=False)
        client = await stack.enter_async_context(
            AdminClient(
                transport=httpx2.ASGITransport(app=made.app),
                base_url="http://testserver",
                headers={"Host": LOCALHOST},
            )
        )
        client.app = made.app
        response = await client.post(
            "/login",
            data={"username": "root", "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert response.status_code == 303
        page = await client.get("/")
        client.headers["x-csrf-token"] = csrf_from_html(page.text)
        yield client


def test_check_refuses_notebook_role_with_empty_notebook_login() -> None:
    data = FormFields(role_form_data(notebook_login=""))
    draft = parse(data, data.getlist)
    checked = check(draft, local_owner(), [], direct_on=True, logins=LOGINS)
    assert checked.problems
    assert checked.role is None
    assert any("login" in problem.lower() for problem in checked.problems)


async def test_role_form_template_omits_server_login_fallback_option(
    root_client: AdminClient,
) -> None:
    response = await root_client.get("/admin/roles/new?role=nb-admin")
    assert response.status_code == 200
    page = response.text
    assert 'name="notebook_login"' in page
    select_block = page.split('name="notebook_login"', 1)[1].split(
        "</select>", 1
    )[0]
    assert '<option value="analysts"' in select_block
    assert '<option value="ops"' in select_block
    assert 'value=""' not in select_block
    assert "The login of the server" not in page


async def test_saving_notebook_role_with_empty_login_is_refused(
    root_client: AdminClient, accounts: Accounts
) -> None:
    response = await root_client.post(
        "/admin/roles/add", data=role_form_data(notebook_login="")
    )
    assert response.status_code == 400
    assert "login" in response.text.lower()
    saved = await accounts.get_role("nb-admin")
    assert isinstance(saved, AccessRole)
    assert saved.notebook_login == "ops"


async def test_saving_new_notebook_role_without_configured_logins_is_refused(
    make_client: Callable[..., Any], accounts: Accounts
) -> None:
    plain_config = AdminConfig(
        run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
    )
    async with AsyncExitStack() as stack:
        made = await make_client(plain_config, signed_in=False)
        client = await stack.enter_async_context(
            AdminClient(
                transport=httpx2.ASGITransport(app=made.app),
                base_url="http://testserver",
                headers={"Host": LOCALHOST},
            )
        )
        client.app = made.app
        login = await client.post(
            "/login",
            data={"username": "root", "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert login.status_code == 303
        page = await client.get("/")
        client.headers["x-csrf-token"] = csrf_from_html(page.text)
        response = await client.post(
            "/admin/roles/add", data=role_form_data(name="fresh-nb")
        )
        assert response.status_code == 400
        assert "login" in response.text.lower()
        assert "fresh-nb" not in {r.name for r in await accounts.roles()}
