"""Feature tests: after a save the panel opens the query just saved, also for a shared name (BEANI-1458)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from html import unescape
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._presets import preset
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import SERVER_SECRET, AdminClient, csrf_from_html
from tests.support.database import init_on
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

PASSWORD = "a long password"
SERVER = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)
COUNTING = {"collection": "orders", "pipeline": [{"$count": "n"}]}
MATCHING = {"collection": "orders", "pipeline": [{"$match": {"n": 1}}]}


class Order(Document):
    n: int

    class Settings:
        name = "orders"


@pytest.fixture
async def panel(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> AsyncIterator[Callable[[str], Any]]:
    await scratch_db["orders"].insert_many([{"n": i} for i in range(3)])
    await init_on(scratch_db, Order)
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_role(preset("editor").role("editor"))
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await accounts.create_user("ann", ["editor"], password=PASSWORD)
    apps: dict[str, Any] = {}
    async with AsyncExitStack() as stack:

        async def visit(name: str) -> AdminClient:
            if "app" not in apps:
                made = await make_client(
                    SERVER, signed_in=False, models=[Order]
                )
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


async def _save(
    client: AdminClient, name: str, query: dict[str, Any]
) -> httpx2.Response:
    return await client.post(
        "/c/orders/query/save", data={"q": json.dumps(query), "name": name}
    )


async def test_the_redirect_after_a_save_opens_the_query_just_saved(
    panel: Callable[[str], Any],
) -> None:
    ann = await panel("ann")
    solo = await _save(ann, "solo", COUNTING)
    assert solo.status_code == 303
    opened = unescape((await ann.get(solo.headers["location"])).text)
    assert '"$count"' in opened

    await _save(ann, "report", COUNTING)
    root = await panel("root")
    saved = await _save(root, "report", MATCHING)
    assert saved.status_code == 303
    page = await root.get(saved.headers["location"])
    assert page.status_code == 200
    shown = unescape(page.text)
    assert '"$match"' in shown, "the page of the redirect is not the new query"
    assert '"$count": "n"' not in shown, "the query of another owner was opened"


async def test_the_redirect_opens_the_query_of_that_name_not_another_of_mine(
    panel: Callable[[str], Any],
) -> None:
    root = await panel("root")
    first = await _save(root, "alpha", COUNTING)
    assert first.status_code == 303
    saved = await _save(root, "beta", MATCHING)
    assert saved.status_code == 303
    shown = unescape((await root.get(saved.headers["location"])).text)
    assert '"$match"' in shown
    assert '"$count": "n"' not in shown, "another saved query of mine was opened"


async def test_the_redirect_after_saving_an_analysis_opens_that_query(
    panel: Callable[[str], Any],
) -> None:
    ann = await panel("ann")
    assert (await _save(ann, "report", COUNTING)).status_code == 303
    root = await panel("root")
    saved = await root.post(
        "/c/orders/analysis/save",
        data={"name": "report", "s": ["filter|n|is|1"]},
    )
    assert saved.status_code == 303
    page = await root.get(saved.headers["location"])
    assert page.status_code == 200
    shown = unescape(page.text)
    assert '"$match"' in shown, "the page of the redirect is not the new query"
    assert '"$count": "n"' not in shown, "the query of another owner was opened"
