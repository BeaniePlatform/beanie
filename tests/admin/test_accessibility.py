"""Feature tests scanning rendered admin pages and notebook output for HTML accessibility."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._notebook_setup import notebook_modules
from beanie.platform.admin._notebooks import (
    NotebookProcess,
    Notebooks,
    ProcessLike,
)
from beanie.platform.admin._security import csrf_token
from beanie.platform.admin._sessions import login_csrf
from tests.support.a11y import scan_a11y
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
)
from tests.support.database import dsn_with_database, init_on, server_dsn
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
PASSWORD = "a long password"


class Product(Document):
    name: str
    price: float
    tags: list[str] = []

    class Settings:
        name = "products"


class Pet(Document):
    name: str
    legs: int = 4

    class Settings:
        name = "pets"


async def _fine_login(uri: str) -> None:
    await asyncio.sleep(0)


class _LocalNotebooks(Notebooks):
    """Notebooks subclass passing an explicit login_check for unauthenticated test MongoDB."""

    def _new_process(self, owner: str) -> ProcessLike:
        return NotebookProcess(
            self._dsn,
            self._database,
            self._modules,
            limits=self._limits,
            login_check=_fine_login,
        )


@pytest.fixture
async def shop(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> tuple[AdminClient, str]:
    await init_on(scratch_db, Product, Pet)
    first = await Product(name="Tea", price=3.5, tags=["hot"]).insert()
    await Product(name="Cola", price=2.0).insert()
    login_uri = dsn_with_database(scratch_db.name)
    client: AdminClient = await make_client(
        AdminConfig(
            key=KEY, notebook=NotebookMode.LOCAL, notebook_uri=login_uri
        ),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=[Product, Pet],
    )
    state = client.app.state.admin
    existing = state.notebooks
    assert existing is not None
    state.notebooks = _LocalNotebooks(
        login_uri,
        scratch_db.name,
        notebook_modules(state.models),
        timeout=existing._timeout,
        limits=existing._limits,
        store=existing._store,
        policy=existing._policy,
        retention_days=state.config.output_retention_days,
    )
    return client, str(first.id)


def _assert_clean(findings: list[str], path: str) -> None:
    assert findings == [], f"{path}: " + "; ".join(findings)


async def test_the_local_screens_pass_the_scan(
    shop: tuple[AdminClient, str],
) -> None:
    client, doc_id = shop
    made = await client.post("/notebook", headers=TOKEN)
    notebook = made.headers["location"]
    paths = [
        "/",
        "/c/products",
        "/c/products?q=Tea",
        f"/c/products/d/{doc_id}",
        "/c/products/new",
        "/c/products/schema",
        "/c/products/indexes",
        "/c/products/stats",
        "/c/products/query",
        "/c/products/analysis",
        "/c/products/analysis?s=group%7Cname%7Cn%3Dcount",
        "/c/products/analysis?view=python",
        "/c/products/delete?f=name%7Cis%7CTea",
        "/keys",
        "/c/nope",
        "/notebook",
        notebook,
    ]
    for path in paths:
        response = await client.get(path)
        expected = 404 if path == "/c/nope" else 200
        assert response.status_code == expected, (path, response.status_code)
        _assert_clean(scan_a11y(response.text), path)


async def test_the_notebook_output_passes_the_scan(
    shop: tuple[AdminClient, str],
) -> None:
    client, _ = shop
    made = await client.post("/notebook", headers=TOKEN)
    notebook = made.headers["location"]
    code = (
        "chart.bar({'a': 1, 'b': 2})\nchart.line([1, 3, 2])\n"
        "chart.hist([1, 2, 2, 3], bins=2)\nprint('out')\n"
        "[{'a': 1, 'b': 'x'}]"
    )
    ran = await client.post(
        f"{notebook}/cells/c1/run", data={"code": code}, headers=TOKEN
    )
    assert ran.status_code == 200
    assert "<svg" in ran.text
    _assert_clean(scan_a11y(ran.text, page=False), "a notebook cell")
    page = await client.get(notebook)
    assert page.status_code == 200
    _assert_clean(scan_a11y(page.text), notebook)


async def test_the_server_screens_pass_the_scan(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    accounts = Accounts(scratch_db)
    await accounts._start(indexes=True)
    await accounts.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    app_client: AdminClient = await make_client(
        AdminConfig(
            run=RunMode.SERVER,
            secret=SERVER_SECRET,
            secure_cookies=True,
            assistant=True,
        ),
        signed_in=False,
    )
    login = await app_client.get("/login")
    assert login.status_code == 200
    _assert_clean(scan_a11y(login.text), "/login")
    wrong = await app_client.post(
        "/login",
        data={"username": "root", "password": "nope"},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert wrong.status_code == 401
    _assert_clean(scan_a11y(wrong.text), "a failed login")
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app_client.app),
        base_url="https://testserver",
        headers={"Host": LOCALHOST},
    ) as client:
        signed = await client.post(
            "/login",
            data={"username": "root", "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert signed.status_code == 303
        client.headers["x-csrf-token"] = csrf_from_html(
            (await client.get("/")).text
        )
        for path in (
            "/",
            "/keys",
            "/account/tokens",
            "/account/password",
            "/admin/users",
            "/admin/roles",
        ):
            response = await client.get(path)
            assert response.status_code == 200, path
            _assert_clean(scan_a11y(response.text), path)


def test_the_scanner_finds_the_usual_mistakes() -> None:
    bad = (
        "<html><head></head><body><h1>a</h1><h1>b</h1><h3>c</h3>"
        "<img src=x><input name=q><button></button><a href=/x></a>"
        "<table><tr><td>1</td></tr></table><nav></nav>"
        '<div id=a></div><div id=a></div><div tabindex="3"></div>'
        "</body></html>"
    )
    found = " | ".join(scan_a11y(bad))
    for part in (
        "no lang",
        "no title",
        "no <main>",
        "2 <h1>",
        "skips a level",
        "no alt",
        "has no label",
        "<button> has no name",
        "a link to '/x' has no name",
        "no thead or tbody",
        "<nav> has no aria-label",
        "used more than once",
        "positive tabindex",
        "no skip link",
    ):
        assert part in found, part
