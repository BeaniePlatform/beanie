"""Feature tests for local MCP role (`McpConfig.local_role`) and local toolbox rights."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import LOCAL_ROLE, Session
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")


class Order(Document):
    total: int = 0

    class Settings:
        name = "orders"


class Customer(Document):
    name: str = ""

    class Settings:
        name = "customers"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_local_role") as db:
        await init_on(db, Order, Customer, skip_indexes=True)
        await db["orders"].insert_one({"total": 10})
        await db["customers"].insert_one({"name": "ann"})
        yield db


def test_default_local_role_is_read_and_query_on_all_collections() -> None:
    assert LOCAL_ROLE.mode is Mode.READ_ONLY
    assert LOCAL_ROLE.collections is Collections.ALL
    assert LOCAL_ROLE.rights == frozenset({Right.READ, Right.QUERY})
    assert McpConfig().local_role == LOCAL_ROLE


async def test_local_toolbox_follows_local_role_collections_and_rights(
    shop: AsyncDatabase[Any],
) -> None:
    role = AccessRole(
        name="orders-writer",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Prefix("ord"),),
        rights={Right.READ, Right.QUERY, Right.EDIT},
    )
    session = Session(
        shop,
        Privileges(),
        MemoryAudit(),
        QueryStore(),
        McpConfig(run=RunMode.LOCAL, local_role=role),
        [Order],
    )
    box = session.local_toolbox(auth="stdio")
    assert "change" in [t.name for t in box.tools()]

    ok = await box.call("query", {"collection": "orders"})
    assert ok["ok"] is True

    denied = await box.call("query", {"collection": "customers"})
    assert denied["ok"] is False

    edited = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"total": 10},
            "update": {"$set": {"total": 11}},
            "expected_count": 1,
        },
    )
    assert edited["ok"] is True

    delete_denied = await box.call(
        "change",
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"total": 11},
            "expected_count": 1,
        },
    )
    assert delete_denied["ok"] is False


async def test_local_role_exclusions_hide_collections(
    shop: AsyncDatabase[Any],
) -> None:
    role = AccessRole(
        name="no-customers",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=(Name("customers"),),
        rights={Right.READ, Right.QUERY},
    )
    session = Session(
        shop,
        Privileges(),
        MemoryAudit(),
        QueryStore(),
        McpConfig(run=RunMode.LOCAL, local_role=role),
        [Order, Customer],
    )
    box = session.local_toolbox(auth="stdio")
    assert (await box.call("query", {"collection": "orders"}))["ok"] is True
    assert (await box.call("query", {"collection": "customers"}))[
        "ok"
    ] is False
