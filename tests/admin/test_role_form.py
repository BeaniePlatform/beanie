"""Feature tests for the admin panel role form: parsing, checking, preview, saving, and editing."""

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
from beanie.platform.access import (
    AccessRole,
    Collections,
    Effective,
    Principal,
    RunMode,
)
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._role_form import (
    Draft,
    check,
    draft_of,
    listing,
    parse,
)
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
    await found.create_role(support)
    await found.create_role(editor)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("ed", [editor.name], password=PASSWORD)
    await found.create_user("ann", [support.name], password=PASSWORD)
    await scratch_db["orders"].insert_one({"n": 1})
    await scratch_db["payments"].insert_one({"n": 1})
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start(**options: Any) -> AdminClient:
            if not first:
                first.append(
                    await make_client(CONFIG, signed_in=False, **options)
                )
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


def local_owner() -> Effective:
    return Principal.owner().effective


def test_parse_and_check_all_collections_role() -> None:
    fields = FormFields(
        {
            "name": "analysts",
            "mode": "read-only",
            "collections": "all",
            "all": ["READ", "QUERY", "EXPORT"],
            "exclude_names": "salaries",
            "exclude_prefixes": "audit_",
            "assistant": "on",
            "for_tokens": "on",
        }
    )
    draft = parse(fields, fields.getlist)
    assert draft.name == "analysts"
    assert draft.mode is Mode.READ_ONLY
    assert draft.collections is Collections.ALL
    assert draft.exclude == [Name("salaries"), Prefix("audit_")]
    assert draft.assistant is True
    assert draft.for_tokens is True

    checked = check(
        draft, local_owner(), ["orders", "salaries"], direct_on=True
    )
    assert checked.problems == []
    assert checked.role is not None
    assert checked.role.name == "analysts"
    assert checked.role.exclude == (Name("salaries"), Prefix("audit_"))


def test_parse_refuses_missing_mode_and_bad_collections() -> None:
    fields = FormFields(
        {"name": "bad", "collections": "bogus", "all": ["READ"]}
    )
    draft = parse(fields, fields.getlist)
    checked = check(draft, local_owner(), ["orders"], direct_on=True)
    assert any("bogus" in p for p in checked.problems)
    assert any("Mode is missing" in p for p in checked.problems)


def test_notebook_warning_appears_in_check_lines() -> None:
    draft = Draft(
        name="nb",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ}),
        notebook=True,
        notebook_login="analysts",
    )
    checked_on = check(draft, local_owner(), ["orders"], direct_on=True)
    red_on = [
        line.text for line in checked_on.lines if line.label == "Notebook"
    ]
    assert len(red_on) == 1
    assert "May open a direct notebook" in red_on[0]
    assert "mode (read-only)" in red_on[0]

    checked_off = check(draft, local_owner(), ["orders"], direct_on=False)
    red_off = [
        line.text for line in checked_off.lines if line.label == "Notebook"
    ]
    assert red_off == []


def test_draft_of_and_listing_reflect_access_role_and_administrator() -> None:
    role = AccessRole(
        name="shop",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"), Prefix("cart_")),
        exclude=(Name("orders_secret"),),
        rights={Right.READ, Right.EDIT, Right.ASSISTANT},
        for_tokens=True,
    )
    draft = draft_of(role)
    assert draft.per is True
    assert draft.texts == {
        "select_names": "orders",
        "select_prefixes": "cart_",
        "exclude_names": "orders_secret",
        "exclude_prefixes": "",
    }
    line = listing(role)
    assert "orders" in line.words
    assert "cart_..." in line.words
    assert "no-delete" in line.words
    assert line.builtin is False

    admin_line = listing(ADMINISTRATOR)
    assert admin_line.builtin is True
    assert admin_line.admin is True
    assert admin_line.words == "everything"


async def test_the_form_page_preview_create_and_edit(
    server: Callable[..., Any], accounts: Accounts
) -> None:
    root = await logged_in(server, "root")
    form = await root.get("/admin/roles/new")
    assert form.status_code == 200
    assert 'name="mode"' in form.text
    assert 'name="collections"' in form.text

    preview = await root.post(
        "/admin/roles/preview",
        data={
            "name": "readers",
            "mode": "read-only",
            "collections": "selected",
            "select_names": "orders",
            "all": ["READ", "QUERY"],
        },
    )
    assert preview.status_code == 200
    assert "orders" in preview.text

    created = await root.post(
        "/admin/roles/add",
        data={
            "name": "readers",
            "mode": "read-only",
            "collections": "selected",
            "select_names": "orders",
            "all": ["READ", "QUERY"],
        },
    )
    assert created.status_code == 303
    saved = await accounts.get_role("readers")
    assert isinstance(saved, AccessRole)
    assert saved.select == (Name("orders"),)
    assert saved.rights == frozenset({Right.READ, Right.QUERY})

    editing = await root.get("/admin/roles/new?role=readers")
    assert editing.status_code == 200
    assert "readers" in editing.text

    missing = await root.get("/admin/roles/new?role=nosuch")
    assert missing.status_code == 404


async def test_non_administrator_is_refused_on_new_and_preview(
    server: Callable[..., Any],
) -> None:
    ed = await logged_in(server, "ed")
    assert (await ed.get("/admin/roles/new")).status_code == 403
    assert (await ed.post("/admin/roles/preview", data={})).status_code == 403
