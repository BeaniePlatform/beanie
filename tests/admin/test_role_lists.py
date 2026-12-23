"""Feature tests for assigning and updating multiple roles per user on the admin Users page."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._presets import preset
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    viewer = preset("viewer").role("viewer")
    editor = preset("editor").role("editor")
    await found.create_role(viewer)
    await found.create_role(editor)
    await found.create_user("boss", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("two", ["viewer", "editor"], password=PASSWORD)
    return found


@pytest.fixture
async def boss(
    make_client: Callable[..., Any], accounts: Accounts
) -> AdminClient:
    client = await make_client(CONFIG, signed_in=False)
    response = await client.post(
        "/login",
        data={"username": "boss", "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert response.status_code == 303
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


async def test_the_page_lists_all_the_roles_of_a_person(
    boss: AdminClient,
) -> None:
    page = await boss.get("/admin/users")
    assert page.status_code == 200
    assert "viewer, editor" in page.text
    assert '<select class="input" name="role" multiple>' in page.text
    assert (
        '<select class="input" name="role" multiple aria-label="Roles of two">'
        in page.text
    )


async def test_a_person_is_added_with_several_roles(
    boss: AdminClient, accounts: Accounts
) -> None:
    response = await boss.post(
        "/admin/users/add",
        data={"name": "ann", "role": ["viewer", "editor"]},
    )
    assert response.status_code == 303
    assert (await accounts.get_user("ann")).roles == ("viewer", "editor")


async def test_a_change_replaces_the_list(
    boss: AdminClient, accounts: Accounts
) -> None:
    response = await boss.post(
        "/admin/users/role", data={"name": "two", "role": ["editor"]}
    )
    assert response.status_code == 303
    assert (await accounts.get_user("two")).roles == ("editor",)


async def test_no_role_at_all_is_refused_with_a_hint(
    boss: AdminClient, accounts: Accounts
) -> None:
    response = await boss.post("/admin/users/add", data={"name": "ann"})
    assert response.status_code == 400
    assert "a person needs at least one role" in response.text
    assert "role names" in response.text
    assert "ann" not in {u.name for u in await accounts.users()}
    again = await boss.post("/admin/users/role", data={"name": "two"})
    assert again.status_code == 400
    assert "a person needs at least one role" in again.text
    assert "role names" in again.text
    assert (await accounts.get_user("two")).roles == ("viewer", "editor")
