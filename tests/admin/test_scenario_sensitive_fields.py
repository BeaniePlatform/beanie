"""A Sensitive field in the server panel: plain to the administrator, absent for a role that reads a projecting view."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.fields import Sensitive
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.admin_flow import edit_inline, inline_edit
from tests.support.database import init_on
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.scenario

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)
EMAIL = "ann@example.com"
NEW_EMAIL = "ann.new@example.com"


class Customer(Document):
    name: str
    email: Sensitive[str]

    class Settings:
        name = "sf_customers"
        use_state_management = True


class CustomerCard(Document):
    """The model of the view that leaves the email out."""

    name: str

    class Settings:
        name = "sf_customers_view"


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, Customer, CustomerCard, skip_indexes=True)
    return (Customer, CustomerCard)


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("sf_customers_view"),),
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    await found.create_role(viewer)
    await found.create_user("vera", [viewer.name], password=PASSWORD)
    await scratch_db["sf_customers"].insert_one(
        {"name": "Ann", "email": EMAIL}
    )
    await scratch_db.command(
        "create",
        "sf_customers_view",
        viewOn="sf_customers",
        pipeline=[{"$project": {"email": 0}}],
    )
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


async def signed_in(server: Callable[[], Any], name: str) -> AdminClient:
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


async def _row(db: AsyncDatabase[Any]) -> dict[str, Any]:
    row = await db["sf_customers"].find_one()
    assert row is not None
    return row


async def test_adm_23_a_sensitive_field_is_plain_to_the_administrator_and_gone_for_a_view_role(
    server: Callable[[], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    assert SERVER_SECRET not in repr(CONFIG)
    root = await signed_in(server, "root")
    page = await root.get("/c/sf_customers")
    assert page.status_code == 200
    assert EMAIL in page.text
    row = await scratch_db["sf_customers"].find_one()
    assert row is not None

    changed = await edit_inline(
        root, "sf_customers", row["_id"], {"email": NEW_EMAIL}
    )
    assert changed["status"] == "saved", changed
    assert (await _row(scratch_db))["email"] == NEW_EMAIL
    result = await inline_edit(
        root, "sf_customers", row["_id"], "email", NEW_EMAIL, EMAIL
    )
    assert result["status"] == "saved", result
    assert (await _row(scratch_db))["email"] == EMAIL

    as_csv = await root.get("/c/sf_customers/export", params={"format": "csv"})
    assert list(csv.DictReader(io.StringIO(as_csv.text)))[0]["email"] == EMAIL
    as_json = await root.get(
        "/c/sf_customers/export", params={"format": "json"}
    )
    assert json.loads(as_json.text)[0]["email"] == EMAIL

    journal = [
        e
        async for e in scratch_db[journal_collection(SERVICE_COLLECTION)].find(
            {"security": False}
        )
    ]
    assert journal
    text = json.dumps(journal, default=str)
    assert EMAIL not in text
    assert NEW_EMAIL not in text
    assert '"email"' in text

    role = {
        "name": "reader",
        "mode": "read-only",
        "collections": "selected",
        "select_names": "sf_customers",
        "all": ["READ", "QUERY"],
    }
    previewed = await root.post("/admin/roles/preview", data=role)
    assert previewed.status_code == 200, previewed.text[:300]
    assert 'Collection "sf_customers" has fields marked Sensitive' in (
        previewed.text.replace("&#34;", '"')
    )
    assert "(email)" in previewed.text
    added = await root.post("/admin/roles/add", data=role)
    assert added.status_code == 303, added.text[:300]

    vera = await signed_in(server, "vera")
    view = await vera.get("/c/sf_customers_view")
    assert view.status_code == 200, view.text[:300]
    assert "Ann" in view.text
    assert EMAIL not in view.text
    direct = await vera.get("/c/sf_customers")
    assert direct.status_code == 404
    assert "There is no such collection" in direct.text
