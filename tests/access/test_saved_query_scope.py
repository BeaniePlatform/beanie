"""A person who is not an administrator reads only their own saved queries; an administrator reads all."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie.platform.access import RunMode
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import Session
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

STORE = "_beanie_admin_saved_queries"
QUERY = '{"collection": "orders", "pipeline": []}'


class Order(Document):
    n: int = 0

    class Settings:
        name = "orders"


def _row(owner: str | None, name: str, **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "query_json": QUERY,
        "owner_id": owner,
        "owner_name": owner,
        **more,
    }


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_saved_scope") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_one({"n": 1})
        await db[STORE].insert_many(
            [
                _row("ann", "ann_one"),
                _row("rob", "rob_one"),
                _row("rob", "rob_two"),
                _row(None, "shared"),
            ]
        )
        yield db


async def _names(backing: ServiceBacking) -> list[str]:
    return sorted(row["name"] for row in await backing.load())


async def test_a_backing_without_a_scope_loads_every_query(
    shop: AsyncDatabase[Any],
) -> None:
    assert await _names(ServiceBacking(shop)) == [
        "ann_one",
        "rob_one",
        "rob_two",
        "shared",
    ]


async def test_a_scoped_backing_loads_the_own_and_the_shared_queries_only(
    shop: AsyncDatabase[Any],
) -> None:
    backing = ServiceBacking(shop).only("ann")
    assert await _names(backing) == ["ann_one", "shared"]


async def test_a_scope_of_nobody_loads_the_shared_queries_only(
    shop: AsyncDatabase[Any],
) -> None:
    assert await _names(ServiceBacking(shop).only(None)) == ["shared"]


async def _session(db: AsyncDatabase[Any]) -> Session:
    session = Session(
        db,
        Privileges(),
        MemoryAudit(),
        QueryStore(backing=ServiceBacking(db)),
        McpConfig(run=RunMode.SERVER, mode=Mode.READ_ONLY),
        (Order,),
    )
    await session.accounts._start(indexes=False)
    return session


async def test_the_tools_of_a_person_do_not_read_the_queries_of_others(
    shop: AsyncDatabase[Any], caplog: pytest.LogCaptureFixture
) -> None:
    # a document of another person that cannot be read is named in the log
    # by the reader that loads it
    await shop[STORE].insert_one(
        {"_id": "saved:rob:broken", "owner_id": "rob"}
    )
    session = await _session(shop)
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        box = session.toolbox(user="ann", owner="ann", admin=False)
        listed = await box.call("saved", {"action": "list"})
    assert [q["name"] for q in listed["queries"]] == ["ann_one", "shared"]
    assert "saved:rob:broken" not in caplog.text


async def test_the_tools_of_an_administrator_read_all_the_queries(
    shop: AsyncDatabase[Any], caplog: pytest.LogCaptureFixture
) -> None:
    await shop[STORE].insert_one(
        {"_id": "saved:rob:broken", "owner_id": "rob"}
    )
    session = await _session(shop)
    with caplog.at_level(logging.WARNING, logger="beanie.platform.access"):
        box = session.toolbox(user="root", owner="root", admin=True)
        listed = await box.call("saved", {"action": "list"})
    assert len(listed["queries"]) == 4
    assert "saved:rob:broken" in caplog.text


async def test_a_query_saved_by_a_person_is_kept_for_that_person(
    shop: AsyncDatabase[Any],
) -> None:
    session = await _session(shop)
    box = session.toolbox(user="ann", owner="ann", admin=False)
    saved = await box.call(
        "saved",
        {
            "action": "save",
            "name": "fresh",
            "collection": "orders",
            "pipeline": [],
        },
    )
    assert saved["ok"] is True
    row = await shop[STORE].find_one({"owner_id": "ann", "name": "fresh"})
    assert row is not None
    assert row["owner_id"] == "ann"
