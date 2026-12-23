"""Product scenarios for the MCP `change` tool: insert, update, delete, limits, and refusals."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._odm.privileges import Privileges
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.scenario

WRITER = "orders:view,query,add,change"
FULL = "orders:view,query,add,change,delete"


class Parcel(Document):
    label: str

    class Settings:
        use_soft_delete = True


class Counter(Document):
    value: int


class Order(Document):
    status: str = ""
    total: int = 0
    note: str = ""

    class Settings:
        name = "orders"


class Many(Document):
    index: int = 0

    class Settings:
        name = "many"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_scenario_change") as db:
        await init_on(db, Order)
        await db["orders"].insert_many(
            [
                {"status": "paid" if i % 2 else "new", "total": 10 * (i + 1)}
                for i in range(4)
            ]
        )
        yield db


async def test_change_tool_and_operations_follow_rights(
    shop: AsyncDatabase[Any],
) -> None:
    assert "orders" in await shop.list_collection_names()
    names: dict[str, Any] = {}
    for label, grant in [
        ("no write right", "orders:view,query"),
        ("add", "orders:view,query,add"),
        ("change", "orders:view,query,change"),
        ("delete", "orders:view,query,delete"),
    ]:
        assistant = LocalAssistant(shop, grant, models=[Order])
        tool = [t for t in assistant.box.tools() if t.name == "change"]
        names[label] = (
            tool[0].schema["properties"]["step"]["enum"] if tool else None
        )
    assert names["no write right"] is None
    assert names["add"] == ["insert"]
    assert names["change"] == ["update", "change"]
    assert names["delete"] == ["delete", "restore"]


async def test_insert_dry_run_and_commit(shop: AsyncDatabase[Any]) -> None:
    assistant = LocalAssistant(shop, WRITER, models=[Order])
    dry = await assistant.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": [{"status": "new", "total": 50}],
            "dry_run": True,
        },
    )
    assert dry["ok"] is True
    assert dry["matched"] == 1
    assert dry["affected"] == 0
    assert await shop["orders"].count_documents({}) == 4

    done = await assistant.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": [
                {"status": "new", "total": 50},
                {"status": "paid", "total": 60},
            ],
        },
    )
    assert done["ok"] is True
    assert done["affected"] == 2
    assert len(done["ids"]) == 2
    assert await shop["orders"].count_documents({}) == 6


async def test_update_one_dry_run_many_and_zero_matches(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, WRITER, models=[Order])
    one = await assistant.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"total": 10},
            "update": {"$set": {"status": "paid"}},
            "expected_count": 1,
        },
    )
    assert one["affected"] == 1

    dry = await assistant.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"status": "new"},
            "update": {"$inc": {"total": 1}},
            "many": True,
            "dry_run": True,
        },
    )
    assert dry["matched"] == 1
    assert dry["affected"] == 0

    many = await assistant.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"status": "paid"},
            "update": {"$inc": {"total": 1}},
            "many": True,
            "expected_count": 3,
        },
    )
    assert many["affected"] == 3

    none_matched = await assistant.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"total": 999},
            "update": {"$set": {"status": "archived"}},
        },
    )
    assert none_matched["ok"] is True
    assert none_matched["matched"] == 0


async def test_delete_of_a_model_without_soft_delete_removes_the_rows(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, FULL, models=[Order])
    gone = await assistant.call(
        "change",
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"total": 40},
            "expected_count": 1,
        },
    )
    assert gone["ok"] is True
    assert gone["affected"] == 1
    assert await shop["orders"].count_documents({}) == 3


async def test_soft_and_hard_delete_with_model() -> None:
    async with scratch_database("mcp_scenario_change_soft_delete") as db:
        await init_on(db, Parcel)
        for label in ["first", "second", "third"]:
            await Parcel(label=label).insert()
        collection = Parcel.beanie_model.settings.name
        assert collection is not None
        grant = f"{collection}:view,query,delete"

        soft = LocalAssistant(db, grant, models=[Parcel])
        marked = await soft.call(
            "change",
            {
                "way": "query",
                "step": "delete",
                "collection": collection,
                "filter": {"label": "first"},
                "expected_count": 1,
            },
        )
        assert marked["ok"] is True
        assert "marked" in " ".join(marked["notes"])
        assert await db[collection].count_documents({}) == 3

        hard_off = await soft.call(
            "change",
            {
                "way": "query",
                "step": "delete",
                "collection": collection,
                "filter": {"label": "second"},
                "hard": True,
                "expected_count": 1,
            },
        )
        assert_refused(hard_off)

        allowed = LocalAssistant(
            db, grant, models=[Parcel], allow_hard_delete=True
        )
        removed = await allowed.call(
            "change",
            {
                "way": "query",
                "step": "delete",
                "collection": collection,
                "filter": {"label": "second"},
                "hard": True,
                "expected_count": 1,
            },
        )
        assert removed["ok"] is True
        assert removed["affected"] == 1
        assert await db[collection].count_documents({}) == 2

        both = LocalAssistant(
            db, f"{collection}:view,query,change,delete", models=[Parcel]
        )
        marks = await both.call(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": collection,
                "filter": {"label": "third"},
                "update": {"$set": {"_deleted_at": "2026-01-01T00:00:00Z"}},
                "expected_count": 1,
            },
        )
        assert marks["ok"] is True

        no_delete = LocalAssistant(
            db, f"{collection}:view,query,change", models=[Parcel]
        )
        assert_refused(
            await no_delete.call(
                "change",
                {
                    "way": "query",
                    "step": "update",
                    "collection": collection,
                    "filter": {"label": "first"},
                    "update": {"$set": {"_deleted_at": None}},
                    "expected_count": 1,
                },
            )
        )


async def test_max_affected_limit() -> None:
    async with scratch_database("mcp_scenario_change_limits") as db:
        await init_on(db, Many)
        await db["many"].insert_many([{"index": i} for i in range(150)])
        default_limit = LocalAssistant(
            db, "many:view,query,add,change", models=[Many]
        )
        assert_refused(
            await default_limit.call(
                "change",
                {
                    "way": "query",
                    "step": "update",
                    "collection": "many",
                    "filter": {"index": {"$gte": 0}},
                    "update": {"$set": {"flagged": True}},
                    "many": True,
                },
            )
        )

        raised = LocalAssistant(
            db, "many:view,query,add,change", max_affected=200, models=[Many]
        )
        done = await raised.call(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": "many",
                "filter": {"index": {"$gte": 0}},
                "update": {"$set": {"flagged": True}},
                "many": True,
                "expected_count": 150,
            },
        )
        assert done["affected"] == 150

        assert_refused(
            await default_limit.call(
                "change",
                {
                    "way": "object",
                    "step": "insert",
                    "collection": "many",
                    "documents": [{"index": i} for i in range(150)],
                },
            )
        )


async def test_a_write_by_filter_does_not_check_the_model_types() -> None:
    async with scratch_database("mcp_scenario_change_model_mql") as db:
        await init_on(db, Counter)
        await Counter(value=1).insert()
        collection = Counter.beanie_model.settings.name
        assert collection is not None
        model_writer = LocalAssistant(
            db, f"{collection}:view,query,change", models=[Counter]
        )
        stored = await model_writer.call(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": collection,
                "filter": {"value": 1},
                "update": {"$set": {"value": "abc"}},
                "expected_count": 1,
            },
        )
        assert stored["ok"] is True
        raw = await db[collection].find_one()
        assert raw is not None
        assert raw["value"] == "abc"


async def test_database_privileges_are_write_ceiling(
    shop: AsyncDatabase[Any],
) -> None:
    reads = Privileges(
        restricted=True, resources=(("", "", frozenset({"find"})),)
    )
    assistant = LocalAssistant(shop, FULL, privileges=reads, models=[Order])
    assert_refused(
        await assistant.call(
            "change",
            {
                "way": "object",
                "step": "insert",
                "collection": "orders",
                "documents": [{"status": "new", "total": 1}],
            },
        )
    )
    assert await shop["orders"].count_documents({}) == 4


async def test_change_refusals(shop: AsyncDatabase[Any]) -> None:
    assistant = LocalAssistant(
        shop, FULL, "copy:view,query,add", models=[Order]
    )
    cases: list[dict[str, Any]] = [
        {"collection": "orders"},
        {"way": "query", "step": "drop", "collection": "orders"},
        {"way": "object", "step": "insert", "documents": [{"total": 1}]},
        {
            "way": "object",
            "step": "insert",
            "collection": "nope",
            "documents": [{"total": 1}],
        },
        {"way": "object", "step": "insert", "collection": "orders"},
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": "bad",
        },
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": [],
        },
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": [1],
        },
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "update": {"$set": {"status": "paid"}},
        },
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"total": 10},
        },
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {},
            "update": {"$set": {"status": "paid"}},
        },
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"total": 10},
            "update": {"status": "paid"},
        },
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"total": 10},
            "update": {"$zz": {"status": "paid"}},
        },
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"$where": "1"},
            "update": {"$set": {"status": "paid"}},
        },
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"status": "paid"},
            "update": {"$set": {"status": "new"}},
        },
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"status": "paid"},
            "update": {"$set": {"status": "new"}},
            "many": True,
            "expected_count": 9,
        },
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"total": 10},
            "update": {"$set": {"_id": 5}},
            "expected_count": 1,
        },
        {
            "way": "query",
            "step": "write_pipeline",
            "collection": "orders",
            "pipeline": "bad",
        },
        {
            "way": "query",
            "step": "write_pipeline",
            "collection": "orders",
            "pipeline": [{"$match": {}}],
        },
        {
            "way": "query",
            "step": "write_pipeline",
            "collection": "orders",
            "pipeline": [{"$out": "copy"}, {"$match": {}}],
        },
        {
            "way": "query",
            "step": "write_pipeline",
            "collection": "orders",
            "pipeline": [{"$out": "elsewhere"}],
        },
    ]
    for request in cases:
        assert_refused(await assistant.call("change", request))

    changer_only = LocalAssistant(
        shop, "orders:view,query,change", models=[Order]
    )
    right_cases: list[dict[str, Any]] = [
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"total": 10},
            "expected_count": 1,
        },
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": [{"total": 1}],
        },
        {
            "way": "query",
            "step": "write_pipeline",
            "collection": "orders",
            "pipeline": [{"$out": "copy"}],
        },
    ]
    for request in right_cases:
        assert_refused(await changer_only.call("change", request))
