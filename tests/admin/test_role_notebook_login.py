"""Feature tests for choosing, keeping, and clearing the notebook login of a role in the role form."""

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
from beanie.platform.admin._role_form import check, draft_of, parse
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
LOGINS = {"analysts": False, "ops": True}
ALL_DATA = tuple(r for r in Right if r.group is Group.DATA)
ADMIN_RIGHTS = tuple(r for r in Right if r.group.value == "administration")
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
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
        "replace": "1",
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


def make_server_factory(
    make_client: Callable[..., Any],
    stack: AsyncExitStack,
    config: AdminConfig,
) -> Callable[..., Any]:
    first: list[AdminClient] = []

    async def start(**options: Any) -> AdminClient:
        if not first:
            first.append(await make_client(config, signed_in=False, **options))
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

    return start


@pytest.fixture
async def server_with_logins(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    cfg = CONFIG.model_copy(update={"notebook_logins": LOGINS})
    async with AsyncExitStack() as stack:
        yield make_server_factory(make_client, stack, cfg)


@pytest.fixture
async def plain_server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    async with AsyncExitStack() as stack:
        yield make_server_factory(make_client, stack, CONFIG)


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


def test_the_form_carries_the_login_of_the_draft() -> None:
    data = FormFields(role_form_data(notebook_login="ops"))
    draft = parse(data, data.getlist)
    assert draft.notebook_login == "ops"
    assert draft.login_in_form is True


def test_an_empty_choice_means_the_login_of_the_server() -> None:
    data = FormFields(role_form_data(notebook_login=""))
    draft = parse(data, data.getlist)
    assert draft.notebook_login is None
    assert draft.login_in_form is True


def test_a_form_without_the_field_does_not_speak_for_the_login() -> None:
    data = FormFields(role_form_data())
    draft = parse(data, data.getlist)
    assert draft.notebook_login is None
    assert draft.login_in_form is False


def test_the_draft_of_a_role_has_its_login() -> None:
    role = AccessRole(
        name="r",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="ops",
    )
    assert draft_of(role).notebook_login == "ops"


def test_a_name_the_runners_do_not_hold_is_a_problem_in_words() -> None:
    data = FormFields(role_form_data(notebook_login="nobody"))
    draft = parse(data, data.getlist)
    checked = check(draft, local_owner(), [], direct_on=True, logins=LOGINS)
    (problem,) = checked.problems
    assert "nobody" in problem
    assert "analysts" in problem
    assert "ops" in problem


def test_a_held_name_is_no_problem() -> None:
    data = FormFields(role_form_data(notebook_login="ops"))
    draft = parse(data, data.getlist)
    checked = check(draft, local_owner(), [], direct_on=True, logins=LOGINS)
    assert checked.problems == []


def test_without_the_right_the_choice_is_not_looked_at() -> None:
    data = FormFields(role_form_data(notebook_login="nobody"))
    del data["notebook"]
    draft = parse(data, data.getlist)
    checked = check(draft, local_owner(), [], direct_on=True, logins=LOGINS)
    assert checked.problems == []


def test_a_name_posted_when_no_logins_are_configured_is_refused() -> None:
    data = FormFields(role_form_data(notebook_login="ghost"))
    draft = parse(data, data.getlist)
    checked = check(draft, local_owner(), [], direct_on=True, logins={})
    (problem,) = checked.problems
    assert "ghost" in problem


async def test_the_form_page_offers_the_names_and_marks_the_role_login(
    server_with_logins: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.set_role_notebook_login("nb-admin", "ops")
    root = await logged_in(server_with_logins, "root")
    page = (await root.get("/admin/roles/new?role=nb-admin")).text
    assert 'name="notebook_login"' in page
    assert '<option value="analysts"' in page
    assert '<option value="ops" selected' in page


async def test_a_save_stores_the_chosen_login(
    server_with_logins: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server_with_logins, "root")
    response = await root.post(
        "/admin/roles/add", data=role_form_data(notebook_login="analysts")
    )
    assert response.status_code == 303
    assert (await accounts.get_role("nb-admin")).notebook_login == "analysts"


async def test_a_save_with_an_unknown_name_is_refused(
    server_with_logins: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.set_role_notebook_login("nb-admin", "ops")
    root = await logged_in(server_with_logins, "root")
    response = await root.post(
        "/admin/roles/add", data=role_form_data(notebook_login="nobody")
    )
    assert response.status_code == 400
    assert "nobody" in response.text
    assert (await accounts.get_role("nb-admin")).notebook_login == "ops"


async def test_an_empty_choice_is_refused_and_keeps_the_login(
    server_with_logins: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.set_role_notebook_login("nb-admin", "ops")
    root = await logged_in(server_with_logins, "root")
    response = await root.post(
        "/admin/roles/add", data=role_form_data(notebook_login="")
    )
    assert response.status_code == 400
    assert (await accounts.get_role("nb-admin")).notebook_login == "ops"


async def test_a_save_without_the_field_keeps_the_login(
    server_with_logins: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.set_role_notebook_login("nb-admin", "ops")
    root = await logged_in(server_with_logins, "root")
    response = await root.post("/admin/roles/add", data=role_form_data())
    assert response.status_code == 303
    assert (await accounts.get_role("nb-admin")).notebook_login == "ops"


async def test_saving_the_role_in_the_plain_form_keeps_its_login(
    plain_server: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.set_role_notebook_login("nb-admin", "analysts")
    root = await logged_in(plain_server, "root")
    response = await root.post("/admin/roles/add", data=role_form_data())
    assert response.status_code == 303
    role = await accounts.get_role("nb-admin")
    assert Right.NOTEBOOK in role.rights
    assert role.notebook_login == "analysts"


async def test_taking_the_right_in_the_form_takes_the_login_too(
    plain_server: Callable[..., Any], accounts: Accounts
) -> None:
    await accounts.set_role_notebook_login("nb-admin", "analysts")
    root = await logged_in(plain_server, "root")
    data = role_form_data()
    del data["notebook"]
    response = await root.post("/admin/roles/add", data=data)
    assert response.status_code == 303
    role = await accounts.get_role("nb-admin")
    assert Right.NOTEBOOK not in role.rights
    assert role.notebook_login is None
