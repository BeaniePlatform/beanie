"""Feature tests for comparing notebook_login when granting roles with Right.NOTEBOOK
through the Admin panel (Users page and Approvals page). Real app and DB, no mocks.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx2
import pytest
from markupsafe import escape as html_escape
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.notebook import _right as right
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._approvals import WAITING, Approvals
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    mount_approval_pages,
)
from tests.support.database import init_on, server_dsn
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

PASSWORD = "a long password for notebook grants"
NOW = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.UTC)
CONFIG = AdminConfig(
    run=RunMode.SERVER,
    secret=SERVER_SECRET,
    secure_cookies=True,
    notebook=NotebookMode.CONTAINER,
    notebook_image="own",
    notebook_runner="http://runner.invalid",
    notebook_runner_token="r" * 40,
    notebook_gateway_token="g" * 40,
    notebook_gateway=f"{LOCALHOST}:{closed_port()}",
    notebook_logins={"orders_ro": False, "payroll_rw": True},
)


class LedgerEntry(Document):
    label: str
    amount: int = 0

    class Settings:
        name = "ledger_entries"


@pytest.fixture
async def options(scratch_db: AsyncDatabase[Any]) -> dict[str, Any]:
    await init_on(scratch_db, LedgerEntry)
    return {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [LedgerEntry],
    }


@pytest.fixture
async def people(scratch_db: AsyncDatabase[Any]) -> Accounts:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    orders_mgr = AccessRole(
        name="orders_mgr",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights={
            Right.READ,
            Right.QUERY,
            Right.CREATE,
            Right.EDIT,
            Right.DELETE,
            Right.MANAGE_USERS,
            Right.APPROVE_ACCOUNTS,
            Right.NOTEBOOK,
        },
        notebook_login="orders_ro",
    )
    orders_nb = AccessRole(
        name="orders_nb",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="orders_ro",
    )
    payroll_nb = AccessRole(
        name="payroll_nb",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ, Right.NOTEBOOK},
        notebook_login="payroll_rw",
    )
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    for role in (orders_mgr, orders_nb, payroll_nb, viewer):
        await accounts.create_role(role)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user(
        "orders_boss", ["orders_mgr"], password=PASSWORD
    )
    await accounts.create_user("plain_user", ["viewer"], password=PASSWORD)
    await accounts.create_user(
        "payroll_user", ["payroll_nb"], password=PASSWORD
    )
    return accounts


@pytest.fixture
async def visit(
    make_client: Callable[..., Any],
    options: dict[str, Any],
    people: Accounts,
) -> AsyncIterator[Callable[[str], Any]]:
    apps: dict[str, Any] = {}
    opened: list[AdminClient] = []

    async def person(name: str) -> AdminClient:
        if "app" not in apps:
            cfg = CONFIG.model_copy(
                update={"notebook_gateway": f"{LOCALHOST}:{closed_port()}"}
            )
            made = await make_client(cfg, signed_in=False, **options)
            mount_approval_pages(made.app)
            apps["app"] = made.app
        client = AdminClient(
            transport=httpx2.ASGITransport(app=apps["app"]),
            base_url="https://testserver",
            headers={"Host": LOCALHOST},
        )
        client.app = apps["app"]
        done = await client.post(
            "/login",
            data={"username": name, "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert done.status_code == 303
        page = await client.get("/")
        client.headers["x-csrf-token"] = csrf_from_html(page.text)
        opened.append(client)
        return client

    yield person
    for client in opened:
        await client.aclose()


async def _entries(
    db: AsyncDatabase[Any], action: str
) -> list[dict[str, Any]]:
    return [
        entry
        async for entry in db[journal_collection(SERVICE_COLLECTION)].find(
            {"security": True, "action": action}
        )
    ]


def _offered_role_options(html: str) -> list[str]:
    match = re.search(
        r'<select[^>]*name="role"[^>]*>(.*?)</select>', html, re.DOTALL
    )
    if not match:
        return []
    return re.findall(r'<option[^>]*value="([^"]+)"', match.group(1))


def _assert_login_mismatch_html(html: str, login: str) -> None:
    assert login in html
    assert "notebook login" in html.lower()


async def test_panel_user_add_refuses_mismatched_notebook_login(
    visit: Callable[[str], Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("orders_boss")
    done = await client.post(
        "/admin/users/add",
        data={"name": "escalated", "password": PASSWORD, "role": "payroll_nb"},
    )
    assert done.status_code == 400
    _assert_login_mismatch_html(done.text, "payroll_rw")
    assert "escalated" not in {u.name for u in await people.users()}
    assert await _entries(scratch_db, "grant") == []


async def test_panel_user_role_refuses_mismatched_notebook_login(
    visit: Callable[[str], Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("orders_boss")
    done = await client.post(
        "/admin/users/role",
        data={"name": "plain_user", "role": "payroll_nb"},
    )
    assert done.status_code == 400
    _assert_login_mismatch_html(done.text, "payroll_rw")
    assert (await people.get_user("plain_user")).roles == ("viewer",)
    assert await _entries(scratch_db, "grant") == []


async def test_panel_user_role_refuses_self_grant_for_notebook_roles(
    visit: Callable[[str], Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("orders_boss")

    same_login = await client.post(
        "/admin/users/role",
        data={"name": "orders_boss", "role": "orders_nb"},
    )
    assert same_login.status_code == 400
    assert html_escape(right.SELF_GRANT) in same_login.text
    assert (await people.get_user("orders_boss")).roles == ("orders_mgr",)

    other_login = await client.post(
        "/admin/users/role",
        data={"name": "orders_boss", "role": "payroll_nb"},
    )
    assert other_login.status_code == 400
    assert (
        "payroll_rw" in other_login.text
        or html_escape(right.SELF_GRANT) in other_login.text
    )
    assert (await people.get_user("orders_boss")).roles == ("orders_mgr",)
    assert await _entries(scratch_db, "grant") == []


async def test_panel_user_add_and_role_allow_matching_notebook_login(
    visit: Callable[[str], Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("orders_boss")
    added = await client.post(
        "/admin/users/add",
        data={"name": "new_orders", "password": PASSWORD, "role": "orders_nb"},
    )
    assert added.status_code == 303
    assert (await people.get_user("new_orders")).roles == ("orders_nb",)

    moved = await client.post(
        "/admin/users/role",
        data={"name": "plain_user", "role": "orders_nb"},
    )
    assert moved.status_code == 303
    assert (await people.get_user("plain_user")).roles == ("orders_nb",)
    grants = await _entries(scratch_db, "grant")
    assert {entry["detail"]["target"] for entry in grants} == {
        "new_orders",
        "plain_user",
    }


async def test_panel_user_password_reset_refuses_mismatched_notebook_login_holder(
    visit: Callable[[str], Any],
    people: Accounts,
) -> None:
    client = await visit("orders_boss")
    done = await client.post(
        "/admin/users/password",
        data={"name": "payroll_user", "password": "a brand new password 123"},
    )
    assert done.status_code == 400
    _assert_login_mismatch_html(done.text, "payroll_rw")
    assert await people.check_password("payroll_user", PASSWORD) is True
    assert (
        await people.check_password("payroll_user", "a brand new password 123")
        is False
    )


async def test_panel_user_role_change_and_delete_refuse_mismatched_notebook_login_holder(
    visit: Callable[[str], Any],
    people: Accounts,
    scratch_db: AsyncDatabase[Any],
) -> None:
    client = await visit("orders_boss")

    changed = await client.post(
        "/admin/users/role",
        data={"name": "payroll_user", "role": "viewer"},
    )
    assert changed.status_code == 400
    _assert_login_mismatch_html(changed.text, "payroll_rw")
    assert (await people.get_user("payroll_user")).roles == ("payroll_nb",)

    deleted = await client.post(
        "/admin/users/delete",
        data={"name": "payroll_user"},
    )
    assert deleted.status_code == 400
    _assert_login_mismatch_html(deleted.text, "payroll_rw")
    assert "payroll_user" in {u.name for u in await people.users()}
    assert await _entries(scratch_db, "revoke") == []


async def test_panel_administrator_can_grant_any_notebook_login(
    visit: Callable[[str], Any],
    people: Accounts,
) -> None:
    client = await visit("root")
    done = await client.post(
        "/admin/users/add",
        data={
            "name": "new_payroll",
            "password": PASSWORD,
            "role": "payroll_nb",
        },
    )
    assert done.status_code == 303
    assert (await people.get_user("new_payroll")).roles == ("payroll_nb",)


async def test_panel_approvals_hides_and_refuses_mismatched_notebook_login(
    visit: Callable[[str], Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    approvals = Approvals(scratch_db)
    waiting = await approvals.request(
        "google", "sub-payroll", "waiter@corp.example", now=NOW
    )

    client = await visit("orders_boss")
    page = await client.get("/admin/approvals")
    assert page.status_code == 200
    offered = _offered_role_options(page.text)
    assert "orders_nb" in offered
    assert "payroll_nb" not in offered

    refused = await client.post(
        "/admin/approvals/approve",
        data={"id": waiting.id, "role": "payroll_nb"},
    )
    assert refused.status_code == 400
    _assert_login_mismatch_html(refused.text, "payroll_rw")
    still_waiting = await approvals.waiting(now=NOW)
    assert [item.id for item in still_waiting] == [waiting.id]
    assert still_waiting[0].status == WAITING
    assert await _entries(scratch_db, "grant") == []
