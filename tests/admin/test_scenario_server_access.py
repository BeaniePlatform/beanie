"""A server panel with real people: what each role may touch, and what stops a request that does not belong."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import httpx2
import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.admin import ActionContext, AdminConfig, ModelAdmin
from beanie.platform.admin._security import MAX_BODY
from beanie.platform.admin._sessions import login_csrf
from tests.support.admin import (
    EMBEDDED_TOKEN,
    SERVER_SECRET,
    AdminClient,
    csrf_from_html,
    open_embedded_client,
)
from tests.support.admin_flow import notice_of
from tests.support.database import init_on
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.scenario

PASSWORD = "a long password"
CONFIG = AdminConfig(
    run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
)


class Customer(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "sa_customers"
        use_state_management = True


class Order(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "sa_orders"
        use_state_management = True


class OrderLine(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "sa_orders_lines"
        use_state_management = True


class Invoice(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "sa_invoices"
        use_state_management = True


class Salary(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "sa_salary"
        use_state_management = True


class AuditEntry(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "sa_audit_log"
        use_state_management = True


MODELS: tuple[type[Document], ...] = (
    Customer,
    Order,
    OrderLine,
    Invoice,
    Salary,
    AuditEntry,
)
NAMES = [
    "sa_customers",
    "sa_orders",
    "sa_orders_lines",
    "sa_invoices",
    "sa_salary",
    "sa_audit_log",
]


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def accounts(scratch_db: AsyncDatabase[Any]) -> Accounts:
    found = Accounts(scratch_db)
    await found._start(indexes=True)
    viewer = AccessRole(
        name="viewer",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ}),
    )
    analysts = AccessRole(
        name="analysts",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=(Name("sa_salary"), Prefix("sa_audit")),
        rights=frozenset(
            {Right.READ, Right.QUERY, Right.EXPORT, Right.MANAGE_TOKENS}
        ),
    )
    support = AccessRole(
        name="support",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("sa_customers"), Prefix("sa_orders"), Name("sa_salary")),
        rights=frozenset({Right.READ, Right.CREATE, Right.EDIT, Right.DELETE}),
    )
    for role in (viewer, analysts, support):
        await found.create_role(role)
    await found.create_user("root", [ADMINISTRATOR.name], password=PASSWORD)
    await found.create_user("vera", [viewer.name], password=PASSWORD)
    await found.create_user(
        "ann", [analysts.name, support.name], password=PASSWORD
    )
    for name in NAMES:
        await scratch_db[name].insert_many(
            [{"label": f"{name} one"}, {"label": f"{name} two"}]
        )
    return found


@pytest.fixture
async def server(
    make_client: Callable[..., Any], accounts: Accounts
) -> AsyncIterator[Callable[..., Any]]:
    """A person at a time: each call is a fresh browser on the same panel."""
    first: list[AdminClient] = []
    async with AsyncExitStack() as stack:

        async def start(**options: Any) -> AdminClient:
            if not first:
                client = await make_client(CONFIG, signed_in=False, **options)
                first.append(client)
                return client
            extra = await stack.enter_async_context(
                AdminClient(
                    transport=httpx2.ASGITransport(app=first[0].app),
                    base_url="http://testserver",
                    headers={"Host": LOCALHOST},
                    follow_redirects=False,
                )
            )
            extra.app = first[0].app
            return extra

        yield start


async def _sign_in(client: AdminClient, name: str) -> None:
    answer = await client.post(
        "/login",
        data={"username": name, "password": PASSWORD},
        headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
    )
    assert answer.status_code == 303, answer.text[:300]
    page = await client.get("/")
    client.headers["x-csrf-token"] = csrf_from_html(page.text)


def _close(context: ActionContext) -> str:
    """Close the selected orders."""
    return f"Closed {len(context.ids)} orders."


class OrderAdmin(ModelAdmin):
    actions = [_close]


async def test_adm_59_a_viewer_is_refused_every_write_and_two_roles_merge_by_the_rules(
    server: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    order = await scratch_db["sa_orders"].find_one()
    assert order is not None
    order_id = str(order["_id"])
    before = {n: await scratch_db[n].find().to_list() for n in NAMES}
    viewer = await server(registry={Order: OrderAdmin})
    await _sign_in(viewer, "vera")
    assert (await viewer.get("/c/sa_orders")).status_code == 200
    base = f"/c/sa_orders/d/{order_id}"
    refusals = [
        await viewer.post(
            "/c/sa_orders/inline",
            json={
                "documents": [
                    {
                        "id": order_id,
                        "fields": [{"name": "label", "old": "a", "new": "b"}],
                    }
                ]
            },
        ),
        await viewer.get("/c/sa_orders/new"),
        await viewer.post(
            "/c/sa_orders/new/save",
            data={"mode": "json", "document": '{"label": "n"}'},
        ),
        await viewer.post(base + "/delete", data={}),
        await viewer.post(
            "/c/sa_orders/action",
            data={"action": "_close", "id": [order_id]},
        ),
        await viewer.post(
            "/c/sa_orders/action/run",
            data={"action": "_close", "id": [order_id]},
        ),
        await viewer.get("/c/sa_orders/export?format=json"),
    ]
    assert [r.status_code for r in refusals] == [403] * len(refusals)
    assert (await viewer.get("/admin/tokens")).status_code == 403
    assert {n: await scratch_db[n].find().to_list() for n in NAMES} == before

    ann = await server()
    await _sign_in(ann, "ann")
    seen = {
        name: (
            (await ann.get(f"/c/{name}")).status_code,
            (await ann.get(f"/c/{name}/new")).status_code,
            (await ann.get(f"/c/{name}/export?format=json")).status_code,
        )
        for name in NAMES
    }
    assert seen == {
        # the union of the two roles: what either may open
        "sa_customers": (200, 200, 200),
        "sa_orders": (200, 200, 200),
        "sa_orders_lines": (200, 200, 200),
        # only the analysts reach it, and they read only
        "sa_invoices": (200, 403, 200),
        # excluded by the analysts: no other role brings it back
        "sa_salary": (404, 404, 404),
        "sa_audit_log": (404, 404, 404),
    }
    home = await ann.get("/")
    assert "/c/sa_salary" not in home.text
    assert "/c/sa_audit_log" not in home.text
    # the mode of the support role caps its delete right
    customer = await scratch_db["sa_customers"].find_one()
    assert customer is not None
    erased = await ann.post(
        f"/c/sa_customers/d/{customer['_id']}/delete", data={}
    )
    assert erased.status_code == 403
    assert await scratch_db["sa_customers"].count_documents({}) == 2
    # a right that is not about data is the union of the roles
    assert (await ann.get("/admin/tokens")).status_code == 200
    assert "Delete is not among the rights you hold" in notice_of(erased.text)


async def _age_sessions(
    db: AsyncDatabase[Any], name: str, **ends: dt.datetime
) -> None:
    """Move the end of every session of a person into the past, as time would."""
    user = await db["_beanie_admin_users"].find_one({"name": name})
    assert user is not None
    changed = await db["_beanie_admin_tokens"].update_many(
        {"user_id": user["_id"]}, {"$set": ends}
    )
    assert changed.matched_count >= 1


async def test_adm_63_sessions_end_on_time_or_with_a_new_password_and_forged_or_huge_requests_are_refused(
    server: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    long_ago = dt.datetime.now(dt.UTC).replace(tzinfo=None) - dt.timedelta(
        minutes=1
    )
    for field in ("expires_at", "absolute_at"):
        person = await server()
        await _sign_in(person, "ann")
        assert (await person.get("/")).status_code == 200
        await _age_sessions(scratch_db, "ann", **{field: long_ago})
        expired = await person.get("/c/sa_orders")
        assert expired.status_code == 303, field
        assert expired.headers["location"].startswith("/login?next="), field

    here = await server()
    there = await server()
    await _sign_in(here, "ann")
    await _sign_in(there, "ann")
    assert (await there.get("/")).status_code == 200
    changed = await here.post(
        "/account/password",
        data={
            "current": PASSWORD,
            "new": "another long password",
            "again": "another long password",
        },
    )
    assert changed.status_code == 303
    assert (await here.get("/")).status_code == 200
    gone = await there.get("/")
    assert gone.status_code == 303
    assert gone.headers["location"].startswith("/login?next=")

    me = await server()
    await _sign_in(me, "root")
    token = me.headers["x-csrf-token"]
    form = {"current": "wrong", "new": "x" * 14, "again": "x" * 14}
    assert (
        (await me.post("/account/password", data=form)).status_code == 400
    )  # the token and the origin pass: the password is wrong
    me.headers.pop("x-csrf-token")
    assert (await me.post("/account/password", data=form)).status_code == 403
    assert (
        await me.post(
            "/account/password", data=form, headers={"x-csrf-token": "wrong"}
        )
    ).status_code == 403
    for forged, said in (
        ({"Origin": "http://evil.example"}, "cross-origin"),
        ({"Sec-Fetch-Site": "cross-site"}, "cross-site"),
    ):
        refused = await me.post(
            "/account/password",
            data=form,
            headers={"x-csrf-token": token, **forged},
        )
        assert refused.status_code == 403, forged
        assert f"{said} requests are not allowed" in refused.text
    huge = await me.post(
        "/c/sa_orders/new/save",
        content=b"document=" + b"a" * (MAX_BODY + 1),
        headers={
            "x-csrf-token": token,
            "content-type": "application/x-www-form-urlencoded",
        },
    )
    assert huge.status_code == 413

    page = await me.get("/")
    assert page.status_code == 200
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["cache-control"] == "no-store"
    policy = page.headers["content-security-policy"]
    assert "default-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy


def _local_urls(page: str) -> set[str]:
    """Every address the page points at inside the panel."""
    return set(
        re.findall(
            r'(?:href|action|src|data-inline|hx-get|hx-post)="(/[^"]*)"', page
        )
    )


async def test_adm_42_a_mounted_panel_keeps_its_prefix_and_a_login_cannot_leave_the_site(
    server: Callable[..., Any],
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["sa_orders"].insert_many(
        [{"label": f"order {i:02d}"} for i in range(30)]
    )
    async with open_embedded_client(
        scratch_db,
        root_path="/admin",
        base_url="http://testserver/admin",
        models=[Order],
    ) as mounted:
        for path in (
            "/",
            "/c/sa_orders",
            "/c/sa_orders?view=table&page=2",
            "/c/sa_orders?view=json",
            "/c/sa_orders/new",
            "/query",
        ):
            page = await mounted.get(path)
            assert page.status_code == 200, path
            urls = _local_urls(page.text)
            assert urls, path
            assert {u for u in urls if not u.startswith("/admin/")} == set(), (
                path
            )
        listing = (await mounted.get("/c/sa_orders?view=table")).text
        assert "/admin/c/sa_orders/export?" in listing
        assert 'data-inline="/admin/c/sa_orders/inline"' in listing
        filtered = await mounted.get(
            "/c/sa_orders",
            params={"field": "label", "op": "is", "value": "order 01"},
        )
        assert filtered.status_code == 303
        assert filtered.headers["location"].startswith("/admin/c/sa_orders?")
        new_page = await mounted.get("/c/sa_orders/new")
        assert new_page.status_code == 200
        assert 'action="/admin/c/sa_orders/new/save"' in new_page.text
        saved = await mounted.post(
            "/c/sa_orders/new/save",
            data={"mode": "json", "document": '{"label": "fresh"}'},
            headers=EMBEDDED_TOKEN,
        )
        assert saved.status_code == 303
        assert saved.headers["location"].startswith("/admin/c/sa_orders")

    first = await server()
    async with AdminClient(
        transport=httpx2.ASGITransport(app=first.app, root_path="/admin"),
        base_url="http://testserver",
        headers={"Host": LOCALHOST},
    ) as behind:
        anonymous = await behind.get("/c/sa_orders")
        assert anonymous.status_code == 303
        assert anonymous.headers["location"].startswith("/admin/login?next=")
        landed: dict[str, str] = {}
        for target in (
            "//evil.com",
            "https://evil.com",
            "/\x00x",
            "/c/sa_orders",
        ):
            answer = await behind.post(
                "/login",
                data={
                    "username": "ann",
                    "password": PASSWORD,
                    "next": target,
                },
                headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
            )
            assert answer.status_code == 303, target
            landed[target] = answer.headers["location"]
    assert landed == {
        "//evil.com": "/admin/",
        "https://evil.com": "/admin/",
        "/\x00x": "/admin/",
        "/c/sa_orders": "/admin/c/sa_orders",
    }

    # behind a proxy that delivers the request as https: a Secure host cookie
    # and the HSTS header
    secure = await make_client(
        AdminConfig(
            run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=True
        ),
        signed_in=False,
    )
    async with AdminClient(
        transport=httpx2.ASGITransport(app=secure.app),
        base_url="https://testserver",
        headers={"Host": LOCALHOST},
    ) as proxied:
        done = await proxied.post(
            "/login",
            data={"username": "ann", "password": PASSWORD},
            headers={"x-csrf-token": login_csrf(SERVER_SECRET)},
        )
        assert done.status_code == 303
        parts = [p.strip() for p in done.headers["set-cookie"].split(";")]
        assert parts[0].startswith("__Host-")
        assert "Secure" in parts
        assert "Path=/" in parts
        assert done.headers["strict-transport-security"] == "max-age=31536000"
