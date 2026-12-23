"""Characterization: an administrator lists the saved queries of every owner, each by its own address."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._store import ALL_COLLECTIONS, QueryStore
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

ON_ORDERS: dict[str, Any] = {"collection": "orders", "pipeline": []}


class Order(Document):
    number: int

    class Settings:
        name = "orders"


MODELS = {"orders": Order}


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_saved_owners") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_many([{"number": i} for i in range(3)])
        yield db


async def test_an_administrator_lists_one_name_kept_by_two_people_and_nobody(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    store.save("allo", ON_ORDERS, "kept by nobody")
    await store.asave(
        "allo",
        ON_ORDERS,
        "ann's",
        user="ann",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    await store.asave(
        "allo",
        ON_ORDERS,
        "rob's",
        user="rob",
        owner_name="rob",
        on=ALL_COLLECTIONS,
    )
    box = Toolbox(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS),
        store=store,
        owner="ann",
        owner_name="ann",
        admin=True,
    )
    listed = await box.call("saved", {"action": "list"})
    assert listed["queries"] == [
        {
            "name": "-/allo",
            "description": "kept by nobody",
            "collection": "orders",
            "owner": "nobody",
        },
        {
            "name": "ann/allo",
            "description": "ann's",
            "collection": "orders",
            "owner": "ann",
        },
        {
            "name": "rob/allo",
            "description": "rob's",
            "collection": "orders",
            "owner": "rob",
        },
    ]
    database = await box.call("describe", {})
    assert database["saved"] == ["-/allo", "ann/allo", "rob/allo"]


async def test_a_person_sees_a_shared_query_and_an_own_one_of_another_name(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    store.save("shared", ON_ORDERS, "kept by nobody")
    await store.asave(
        "mine",
        ON_ORDERS,
        "rob's",
        user="rob",
        owner_name="rob",
        on=ALL_COLLECTIONS,
    )
    reader = Toolbox(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS),
        store=store,
        owner="rob",
        owner_name="rob",
    )
    listed = await reader.call("saved", {"action": "list"})
    assert [q["name"] for q in listed["queries"]] == ["mine", "shared"]
    admin = Toolbox(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS),
        store=store,
        owner="ann",
        owner_name="ann",
        admin=True,
    )
    everything = await admin.call("saved", {"action": "list"})
    assert [q["name"] for q in everything["queries"]] == ["mine", "shared"]
