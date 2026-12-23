"""Product scenarios for the MCP `saved` tool: CRUD, sources, owner isolation, rights, and refusals."""

from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.explore._store import QueryStore
from tests.support.database import init_on, scratch_database
from tests.support.mcp import MODEL_NOTE, assert_refused
from tests.support.mcp import LocalAssistant as _LocalAssistant

pytestmark = pytest.mark.scenario


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


MODELS: tuple[type[Document], ...] = (
    OrdersRow,
    CustomersRow,
)


class LocalAssistant(_LocalAssistant):
    """The assistant of these tests: it serves the models above unless it is
    given others."""

    def __init__(
        self,
        db: AsyncDatabase[Any],
        *grant: Any,
        models: Sequence[type[Document]] = MODELS,
        **options: Any,
    ) -> None:
        super().__init__(db, *grant, models=models, **options)


READ = "orders:view,query"

PAID: dict[str, Any] = {
    "action": "save",
    "name": "paid",
    "description": "paid orders",
    "collection": "orders",
    "pipeline": [{"$match": {"status": "paid"}}, {"$sort": {"total": 1}}],
}


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_scenario_saved") as db:
        await init_on(db, *MODELS, skip_indexes=True)
        await db["orders"].insert_many(
            [
                {"status": "paid" if i % 2 else "new", "total": 10 * (i + 1)}
                for i in range(4)
            ]
        )
        await db["customers"].insert_many([{"name": "ann"}])
        yield db


async def test_saved_crud_and_describe_topic(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ)
    saved = await assistant.call("saved", PAID)
    assert saved["ok"] is True
    assert saved["saved_as"] == "paid"

    listed = await assistant.call("saved", {"action": "list"})
    assert listed["queries"] == [
        {"name": "paid", "description": "paid orders", "collection": "orders"}
    ]

    described = await assistant.call("describe", {"topic": "saved"})
    assert [q["name"] for q in described["queries"]] == ["paid"]

    shown = await assistant.call("saved", {"action": "show", "name": "paid"})
    assert shown["query"]["collection"] == "orders"

    ran = await assistant.call("query", {"saved": "paid"})
    assert [doc["total"] for doc in ran["documents"]] == [20, 40]

    deleted = await assistant.call(
        "saved", {"action": "delete", "name": "paid"}
    )
    assert deleted["deleted"] == "paid"
    after = await assistant.call("saved", {"action": "list"})
    assert after["queries"] == []


async def test_saved_from_frame_code_recipe_and_replacement(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ)
    by_code = await assistant.call(
        "saved",
        {
            "action": "save",
            "name": "by_status",
            "code": 'frame("orders").filter({"status": "paid"})',
        },
    )
    assert by_code["saved_as"] == "by_status"

    # Saved from Frame code is stored as its compiled pipeline.
    shown = await assistant.call(
        "saved", {"action": "show", "name": "by_status"}
    )
    assert shown["query"]["pipeline"] == [{"$match": {"status": "paid"}}]

    by_recipe = await assistant.call(
        "saved",
        {
            "action": "save",
            "name": "top_status",
            "recipe": "top_values",
            "args": {"collection": "orders", "field": "status"},
        },
    )
    assert by_recipe["saved_as"] == "top_status"

    listed = await assistant.call("saved", {"action": "list"})
    assert [q["name"] for q in listed["queries"]] == [
        "by_status",
        "top_status",
    ]

    # Saving again with the same name replaces the previous entry.
    await assistant.call("saved", PAID)
    replaced = await assistant.call(
        "saved", dict(PAID, description="updated description")
    )
    assert replaced["ok"] is True
    after = await assistant.call("saved", {"action": "list"})
    paid_entries = [q for q in after["queries"] if q["name"] == "paid"]
    assert len(paid_entries) == 1
    assert paid_entries[0]["description"] == "updated description"


async def test_two_owners_isolated_and_rights_followed(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    ann = LocalAssistant(shop, READ, store=store, owner="ann-id")
    bob = LocalAssistant(shop, READ, store=store, owner="bob-id")

    await ann.call("saved", dict(PAID, name="paid_orders"))
    await bob.call(
        "saved",
        dict(
            PAID,
            name="paid_orders",
            pipeline=[{"$match": {"status": "new"}}],
        ),
    )

    ann_list = await ann.call("saved", {"action": "list"})
    assert [q["name"] for q in ann_list["queries"]] == ["paid_orders"]

    mine = await ann.call("query", {"saved": "paid_orders"})
    his = await bob.call("query", {"saved": "paid_orders"})
    assert {doc["status"] for doc in mine["documents"]} == {"paid"}
    assert {doc["status"] for doc in his["documents"]} == {"new"}

    assert_refused(
        await bob.call("saved", {"action": "show", "name": "nobody_has_this"})
    )

    # Rights are re-checked when listing, showing, or running.
    wide = LocalAssistant(
        shop, READ, "customers:view,query", store=store, owner="ann-id"
    )
    await wide.call(
        "saved",
        {
            "action": "save",
            "name": "people",
            "collection": "customers",
            "pipeline": [],
        },
    )
    narrow_list = await ann.call("saved", {"action": "list"})
    assert [q["name"] for q in narrow_list["queries"]] == ["paid_orders"]
    assert_refused(
        await ann.call("saved", {"action": "show", "name": "people"})
    )
    assert_refused(await ann.call("query", {"saved": "people"}))


async def test_save_invisible_collection_and_up_to_one_hundred_saved_queries(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ)
    # A collection the reader cannot use is refused when the query is saved.
    saved = await assistant.call(
        "saved",
        {
            "action": "save",
            "name": "ghost",
            "collection": "customers",
            "pipeline": [],
        },
    )
    assert saved == {
        "ok": False,
        "error": "there is no collection 'customers'",
        "hint": "Collections: orders" + MODEL_NOTE,
    }
    assert_refused(await assistant.call("query", {"saved": "ghost"}))

    for index in range(100):
        created = await assistant.call(
            "saved",
            {
                "action": "save",
                "name": f"query_{index}",
                "collection": "orders",
                "pipeline": [],
            },
        )
        assert created["ok"] is True
    listed = await assistant.call("saved", {"action": "list"})
    assert len(listed["queries"]) == 100
    assert_refused(
        await assistant.call(
            "saved",
            {
                "action": "save",
                "name": "query_100",
                "collection": "orders",
                "pipeline": [],
            },
        ),
        "100",
    )


async def test_saved_refusals(shop: AsyncDatabase[Any]) -> None:
    assistant = LocalAssistant(shop, READ)
    await assistant.call("saved", PAID)
    cases: list[dict[str, Any]] = [
        {},
        {"action": "dance"},
        {"action": "save", "collection": "orders", "pipeline": []},
        {"action": "save", "name": "empty_source"},
        {
            "action": "save",
            "name": "two_sources",
            "collection": "orders",
            "code": 'frame("orders")',
        },
        dict(PAID, name=""),
        dict(PAID, name="paid orders"),
        dict(PAID, name="n" * 65),
        dict(PAID, name="long_desc", description="d" * 1001),
        dict(PAID, name="bad_desc", description={"a": 1}),
        dict(PAID, name="bad_pipe", pipeline="x"),
        {"action": "save", "name": "bad_code", "code": "Nope.find()"},
        {"action": "save", "name": "bad_recipe", "recipe": "nope"},
        {"action": "show", "name": "nope"},
        {"action": "show"},
        {"action": "delete", "name": "nope"},
        {"action": "delete"},
    ]
    for request in cases:
        assert_refused(await assistant.call("saved", request))
