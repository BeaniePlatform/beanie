"""Feature tests for embedded admin mode with host-provided user resolvers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR, Secrets
from beanie.exceptions import AdminSettingsError
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.admin import AdminConfig, create_admin_app
from tests.support.admin import (
    EMBEDDED_SECRET,
    SessionClient,
    csrf_from_html,
    open_embedded_client,
)
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Order(Document):
    total: int = 0

    class Settings:
        name = "orders"


class Payment(Document):
    amount: int = 0

    class Settings:
        name = "payments"


PEOPLE = {
    "ann": Principal(
        name="ann",
        user_id="u-ann",
        roles=(
            AccessRole(
                name="reader",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                exclude=(Name("payments"),),
                rights={Right.READ, Right.QUERY},
            ),
        ),
    ),
    "root": Principal(name="root", user_id="u-root", roles=(ADMINISTRATOR,)),
}


def _resolve(request: Any) -> Principal | None:
    return PEOPLE.get(request.headers.get("x-site-user", ""))


async def _resolve_later(request: Any) -> Principal | None:
    await asyncio.sleep(0)
    return _resolve(request)


@pytest.fixture
async def seeded(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await init_on(scratch_db, Order, Payment, skip_indexes=True)
    await scratch_db["orders"].insert_one({"total": 3})
    await scratch_db["payments"].insert_one({"amount": 1})
    return scratch_db


@pytest.fixture
async def open_client(
    seeded: AsyncDatabase[Any],
) -> AsyncIterator[Callable[..., Any]]:
    async with AsyncExitStack() as stack:

        async def make(
            resolver: Callable[[Any], Any] = _resolve,
            who: str | None = None,
        ) -> SessionClient:
            headers = {"x-site-user": who} if who else {}
            return await stack.enter_async_context(
                open_embedded_client(
                    seeded,
                    auth=resolver,
                    models=[Order, Payment],
                    host="site.example",
                    headers=headers,
                )
            )

        yield make


async def test_unauthenticated_request_gets_401_while_health_is_open(
    open_client: Callable[..., Any],
) -> None:
    client = await open_client()
    assert (await client.get("/")).status_code == 401
    assert (await client.get("/api/v1/status")).status_code == 401
    assert (await client.get("/health")).status_code == 200


async def test_host_user_limits_mode_and_visible_collections(
    open_client: Callable[..., Any],
) -> None:
    client = await open_client(who="ann")
    status = await client.get("/api/v1/status")
    assert status.json()["mode"] == "read-only"
    page = await client.get("/")
    assert "orders" in page.text
    assert "payments" not in page.text


async def test_async_resolver_is_supported(
    open_client: Callable[..., Any],
) -> None:
    client = await open_client(_resolve_later, who="root")
    assert (await client.get("/")).status_code == 200


async def test_mutation_requires_person_specific_csrf_token(
    open_client: Callable[..., Any],
) -> None:
    root = await open_client(who="root")
    token = csrf_from_html((await root.get("/")).text)
    assert token
    assert (
        await root.post(
            "/c/orders/new/save", data={"mode": "json", "document": "{}"}
        )
    ).status_code == 403
    allowed = await root.post(
        "/c/orders/new/save",
        data={"mode": "json", "document": '{"total": 1}'},
        headers={"x-csrf-token": token},
    )
    assert allowed.status_code == 303

    ann = await open_client(who="ann")
    cross = await ann.post(
        "/c/orders/new/save",
        data={"mode": "json", "document": "{}"},
        headers={"x-csrf-token": token},
    )
    assert cross.status_code == 403


def test_embedded_panel_requires_valid_secret(
    scratch_db: AsyncDatabase[Any],
) -> None:
    for empty in (None, ""):
        with pytest.raises(AdminSettingsError, match="secret") as missing:
            create_admin_app(
                AdminConfig(run=RunMode.EMBEDDED, secret=empty),
                database=scratch_db,
                auth=_resolve,
            )
        assert "auth" in missing.value.beanie_hint
        assert "secret" in missing.value.beanie_hint

    for bad in ("short", "a" * 31, "é" * 15):
        with pytest.raises(AdminSettingsError, match="at least 32") as short:
            create_admin_app(
                AdminConfig(run=RunMode.EMBEDDED, secret=bad),
                database=scratch_db,
                auth=_resolve,
            )
        assert "longer secret" in short.value.beanie_hint

    for exact_secret in ("a" * 32, "é" * 16):
        exact = create_admin_app(
            AdminConfig(run=RunMode.EMBEDDED, secret=exact_secret),
            database=scratch_db,
            auth=_resolve,
        )
        assert exact.state.admin.config.run == "embedded"

    rotated = create_admin_app(
        AdminConfig(
            run=RunMode.EMBEDDED, secret=Secrets(current=EMBEDDED_SECRET)
        ),
        database=scratch_db,
        auth=_resolve,
    )
    assert rotated.state.admin.config.run == "embedded"

    app = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        database=scratch_db,
        auth=_resolve,
    )
    assert app.state.admin.config.run == "embedded"
    assert app.state.start_key is None
