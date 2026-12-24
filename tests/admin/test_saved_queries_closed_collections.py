"""Feature tests: the panel lists, opens and deletes only saved queries on collections the viewer may open."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from html import unescape
from typing import Any

import httpx2
import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from beanie.platform.explore._store import ALL_COLLECTIONS, QueryStore
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.database import init_on
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (
    CustomersRow,
    OrdersRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


PASSWORD = "a long password"
SERVER = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)
ORDERS_ONLY = AccessRole(
    name="orders_only",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Name("orders"),),
    rights=frozenset({Right.READ, Right.QUERY}),
)
RECENT = {"collection": "orders", "pipeline": [{"$limit": 3}]}
PAYROLL = {"collection": "customers", "pipeline": [{"$limit": 3}]}
JOINED = {
    "collection": "orders",
    "pipeline": [
        {
            "$lookup": {
                "from": "customers",
                "localField": "customer",
                "foreignField": "_id",
                "as": "who",
            }
        }
    ],
}


@pytest.fixture
async def panel(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> AsyncIterator[Callable[[str], Any]]:
    await scratch_db["orders"].insert_many([{"n": i} for i in range(3)])
    await scratch_db["customers"].insert_many([{"name": "ann"}])
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_role(ORDERS_ONLY)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user("ann", [ORDERS_ONLY.name], password=PASSWORD)
    store = QueryStore(backing=ServiceBacking(scratch_db))
    for name, query in (
        ("recent", RECENT),
        ("payroll_report", PAYROLL),
        ("joined", JOINED),
    ):
        await store.asave(
            name,
            query,
            f"the {name} query",
            user=None,
            owner_name=None,
            on=ALL_COLLECTIONS,
        )
    apps: dict[str, Any] = {}
    async with AsyncExitStack() as stack:

        async def visit(name: str) -> AdminClient:
            if "app" not in apps:
                made = await make_client(SERVER, signed_in=False)
                apps["app"] = made.app
            client = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=apps["app"]),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                )
            )
            client.app = apps["app"]
            signed = await client.post(
                "/login",
                data={"username": name, "password": PASSWORD},
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert signed.status_code == 303
            page = await client.get("/")
            client.headers["x-csrf-token"] = csrf_from_html(page.text)
            return client

        yield visit


async def test_the_query_page_lists_only_queries_on_open_collections(
    panel: Callable[[str], Any],
) -> None:
    ann = await panel("ann")
    page = (await ann.get("/c/orders/query")).text
    assert "recent" in page
    assert "payroll_report" not in page
    assert "joined" not in page
    root = await panel("root")
    everything = (await root.get("/c/orders/query")).text
    for name in ("recent", "payroll_report", "joined"):
        assert name in everything


async def test_the_side_list_leaves_out_a_query_that_joins_a_closed_collection(
    panel: Callable[[str], Any],
) -> None:
    ann = await panel("ann")
    home = (await ann.get("/")).text
    assert "recent" in home
    assert "joined" not in home
    assert "payroll_report" not in home


@pytest.mark.parametrize(
    "name, text",
    [("payroll_report", '"customers"'), ("joined", '"from": "customers"')],
    ids=["closed", "joined"],
)
async def test_a_query_on_a_closed_collection_cannot_be_opened(
    panel: Callable[[str], Any], name: str, text: str
) -> None:
    ann = await panel("ann")
    used = await ann.get(f"/c/orders/query?use={name}")
    page = unescape(used.text)
    assert f"no saved query '{name}'" in page
    assert text not in page
    opened = await ann.get("/c/orders/query?use=recent")
    assert '"$limit"' in unescape(opened.text)


async def test_a_query_on_a_closed_collection_cannot_be_deleted(
    panel: Callable[[str], Any], scratch_db: AsyncDatabase[Any]
) -> None:
    ann = await panel("ann")
    for name in ("payroll_report", "joined"):
        answer = await ann.post("/c/orders/query/delete", data={"name": name})
        assert answer.status_code == 400
        assert "no saved query" in answer.text
    kept = await scratch_db["_beanie_admin_saved_queries"].count_documents({})
    assert kept == 3
