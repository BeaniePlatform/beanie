"""Feature tests for role collection modes (all, non_sensitive, selected) and exclusions across web form and API."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import ADMINISTRATOR
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._role import effective
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._role_form import check, parse
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


class FormFields(dict[str, Any]):
    """Form mapping implementing getlist for role_form.parse."""

    def getlist(self, key: str) -> list[Any]:
        value = self.get(key, [])
        return value if isinstance(value, list) else [value]


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    for name in ("payments", "orders", "products"):
        await scratch_db[name].insert_one({"x": 1})
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[[], Any]]:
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


async def root_of(server: Callable[[], Any], who: str = "root") -> AdminClient:
    client = await server()
    response = await client.post(
        "/login",
        data={"username": who, "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert response.status_code == 303
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)
    return client


async def test_the_new_form_has_the_dropdown_with_three_labelled_entries(
    server: Callable[[], Any],
) -> None:
    root = await root_of(server)
    html = (await root.get("/admin/roles/new")).text
    assert "<select" in html
    assert 'name="collections"' in html
    for value in ("all", "non_sensitive", "selected"):
        assert f'value="{value}"' in html


async def test_saving_all_non_sensitive_and_selected_roles_via_web_form(
    server: Callable[[], Any], accounts: Accounts
) -> None:
    root = await root_of(server)

    # 1. ALL with exclusion
    r1 = await root.post(
        "/admin/roles/add",
        data={
            "name": "all-but-pay",
            "mode": "read-only",
            "collections": "all",
            "exclude_names": "payments",
            "all": ["READ", "QUERY"],
        },
    )
    assert r1.status_code == 303
    role1 = await accounts.get_role("all-but-pay")
    assert role1.collections is Collections.ALL
    assert role1.exclude == (Name("payments"),)

    # 2. NON_SENSITIVE with prefix exclusion
    r2 = await root.post(
        "/admin/roles/add",
        data={
            "name": "ns-role",
            "mode": "read-only",
            "collections": "non_sensitive",
            "exclude_prefixes": "audit_",
            "all": ["READ", "QUERY"],
        },
    )
    assert r2.status_code == 303
    role2 = await accounts.get_role("ns-role")
    assert role2.collections is Collections.NON_SENSITIVE
    assert role2.exclude == (Prefix("audit_"),)

    # 3. SELECTED with names and prefixes
    r3 = await root.post(
        "/admin/roles/add",
        data={
            "name": "sel-role",
            "mode": "no-delete",
            "collections": "selected",
            "select_names": "orders",
            "select_prefixes": "prod",
            "all": ["READ", "EDIT"],
        },
    )
    assert r3.status_code == 303
    role3 = await accounts.get_role("sel-role")
    assert role3.collections is Collections.SELECTED
    assert role3.select == (Name("orders"), Prefix("prod"))

    # 4. SELECTED without any collection is refused
    r4 = await root.post(
        "/admin/roles/add",
        data={
            "name": "empty-sel",
            "mode": "read-only",
            "collections": "selected",
            "all": ["READ"],
        },
    )
    assert r4.status_code == 400


def test_selected_role_with_no_collection_raises_access_error() -> None:
    with pytest.raises(AccessError, match="selects collections") as caught:
        AccessRole(
            name="bad",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            rights={Right.READ},
        )
    assert "select=" in caught.value.beanie_hint


def test_effective_holds_all_checks_exclusions_and_collection_modes() -> None:
    ns_role = AccessRole(
        name="ns",
        mode=Mode.READ_ONLY,
        collections=Collections.NON_SENSITIVE,
        exclude=(Name("payments"),),
        rights={Right.READ, Right.QUERY},
    )
    sel_role = AccessRole(
        name="sel",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ},
    )
    eff = effective([ns_role], non_sensitive=frozenset({"orders", "products"}))
    assert eff.sees("orders") is True
    assert eff.sees("payments") is False
    assert eff.holds_all(sel_role) is True
    assert Principal.owner().effective.holds_all(ns_role) is True

    form = FormFields(
        {
            "name": "check-sel",
            "mode": "read-only",
            "collections": "selected",
            "select_names": "orders",
            "all": ["READ"],
        }
    )
    checked = check(
        parse(form, form.getlist),
        Principal.owner().effective,
        ["orders"],
        direct_on=True,
    )
    assert checked.problems == []
