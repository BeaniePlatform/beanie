"""Product scenarios for the MCP `query` tool: pipelines, Frame code, recipes, limits, rights, and refusals."""

from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._odm.privileges import Privileges
from beanie._rights import Group
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._presets import PRESETS, Preset
from beanie.platform.access._service import DataService
from beanie.platform.explore._store import QueryStore
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant as _LocalAssistant
from tests.support.mcp import assert_refused

pytestmark = pytest.mark.scenario


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class NotesRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "notes"


class EssaysRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "essays"


class ManyRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "many"


class BigRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "big"


MODELS: tuple[type[Document], ...] = (
    OrdersRow,
    CustomersRow,
    ManyRow,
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


class Parcel(Document):
    label: str

    class Settings:
        use_soft_delete = True


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_scenario_query") as db:
        await init_on(db, *MODELS, skip_indexes=True)
        await db["orders"].insert_many(
            [
                {"status": "paid" if i % 2 else "new", "total": 10 * (i + 1)}
                for i in range(4)
            ]
        )
        await db["customers"].insert_many([{"name": "ann"}, {"name": "bob"}])
        yield db


def _preset_grant(preset: Preset, collection: str = "orders") -> str:
    data = [
        right.label.lower()
        for right in sorted(preset.rights, key=str)
        if right.group is Group.DATA
    ]
    return f"{collection}:" + ",".join(data)


async def test_four_ways_to_query(shop: AsyncDatabase[Any]) -> None:
    assistant = LocalAssistant(shop, READ)
    pipeline = await assistant.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [
                {"$match": {"status": "paid"}},
                {"$sort": {"total": 1}},
            ],
        },
    )
    assert pipeline["ok"] is True
    assert [doc["total"] for doc in pipeline["documents"]] == [20, 40]
    assert "frame(" in pipeline["python"]

    code = await assistant.call(
        "query",
        {"code": 'frame("orders").filter({"status": "paid"}).sort("total")'},
    )
    assert code["ok"] is True
    assert [doc["total"] for doc in code["documents"]] == [20, 40]
    assert code["query"]["pipeline"] == pipeline["query"]["pipeline"]

    recipe = await assistant.call(
        "query",
        {
            "recipe": "top_values",
            "args": {"collection": "orders", "field": "status"},
        },
    )
    assert recipe["ok"] is True
    assert {doc["value"] for doc in recipe["documents"]} == {"paid", "new"}

    saved = await assistant.call(
        "saved",
        {
            "action": "save",
            "name": "paid",
            "collection": "orders",
            "pipeline": [{"$match": {"status": "paid"}}],
        },
    )
    assert saved["ok"] is True
    by_name = await assistant.call("query", {"saved": "paid"})
    assert by_name["ok"] is True
    assert len(by_name["documents"]) == 2


async def test_code_query_with_registered_model() -> None:
    async with scratch_database("mcp_scenario_query_model") as db:
        await init_on(db, Parcel)
        await Parcel(label="first").insert()
        await Parcel(label="second").insert()
        collection = Parcel.beanie_model.settings.name
        assert collection is not None
        assistant = LocalAssistant(
            db, f"{collection}:view,query", models=[Parcel]
        )
        answer = await assistant.call(
            "query", {"code": 'Parcel.find(Parcel.label == "second")'}
        )
        assert answer["ok"] is True
        assert [doc["label"] for doc in answer["documents"]] == ["second"]


async def test_limits_and_response_shape(shop: AsyncDatabase[Any]) -> None:
    await shop["many"].insert_many([{"number": i} for i in range(300)])
    assistant = LocalAssistant(shop, "many:view,query")

    default = await assistant.call("query", {"collection": "many"})
    assert default["ok"] is True
    assert default["count"] == 20
    assert default["truncated"] is True

    small = await assistant.call("query", {"collection": "many", "limit": 2})
    assert small["count"] == 2
    assert small["limit"] == 2

    clamped = await assistant.call(
        "query", {"collection": "many", "limit": 5000}
    )
    assert clamped["count"] == 200
    assert clamped["limit"] == 200
    assert any("reduced" in note for note in clamped["notes"])

    narrow = LocalAssistant(
        shop, "many:view,query", default_limit=5, max_limit=10
    )
    narrow_default = await narrow.call("query", {"collection": "many"})
    assert narrow_default["count"] == 5
    narrow_over = await narrow.call(
        "query", {"collection": "many", "limit": 50}
    )
    assert narrow_over["count"] == 10


async def test_plan_only_show_and_sample(shop: AsyncDatabase[Any]) -> None:
    assistant = LocalAssistant(shop, READ)

    planned = await assistant.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$match": {"status": "paid"}}],
            "plan_only": True,
        },
    )
    assert planned["ok"] is True
    assert "documents" not in planned
    assert planned["cost"]["scan"] == "collection"

    shown = await assistant.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [
                {"$group": {"_id": "$status", "count": {"$sum": 1}}},
                {"$sort": {"_id": 1}},
            ],
            "show": {"as": "bars", "x": "_id", "y": "count"},
        },
    )
    assert shown["ok"] is True
    assert shown["query"]["show"] == {"as": "bars", "x": "_id", "y": "count"}

    sampled = await assistant.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$sample": {"size": 4}}, {"$sort": {"total": 1}}],
        },
    )
    assert sampled["ok"] is True
    assert sampled["exact"] is False

    ordinary = await assistant.call("query", {"collection": "orders"})
    assert ordinary["exact"] is True


async def test_save_as_refused_on_query_while_saved_tool_saves(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ)
    refused = await assistant.call(
        "query", {"collection": "orders", "pipeline": [], "save_as": "never"}
    )
    assert_refused(refused, "save_as")

    kept = await assistant.call(
        "saved",
        {
            "action": "save",
            "name": "everything",
            "collection": "orders",
            "pipeline": [],
            "description": "all orders",
        },
    )
    assert kept["ok"] is True
    listed = await assistant.call("saved", {"action": "list"})
    assert [entry["name"] for entry in listed["queries"]] == ["everything"]


async def test_long_strings_and_max_response_bytes() -> None:
    async with scratch_database("mcp_scenario_query_size") as db:
        await init_on(db, NotesRow, EssaysRow, skip_indexes=True)
        await db["notes"].insert_many(
            [{"index": i, "text": "t" * 150} for i in range(100)]
        )
        await db["essays"].insert_one({"text": "e" * 3000})
        box = Toolbox(
            DataService(
                db,
                Policy(max_response_bytes=3000),
                audit=MemoryAudit(),
                models={"notes": NotesRow, "essays": EssaysRow},
            )
        )
        cut = await box.call("query", {"collection": "notes", "limit": 100})
        assert cut["ok"] is True
        assert cut["truncated"] is True
        assert cut["count"] < 100

        long_answer = await box.call("query", {"collection": "essays"})
        assert long_answer["ok"] is True
        short = long_answer["documents"][0]["text"]
        assert short.endswith("...[1000 more characters]")


async def test_soft_delete_with_deleted_flag() -> None:
    async with scratch_database("mcp_scenario_query_soft_delete") as db:
        await init_on(db, Parcel)
        first = await Parcel(label="first").insert()
        await Parcel(label="second").insert()
        await first.delete()
        collection = Parcel.beanie_model.settings.name
        assert collection is not None

        assistant = LocalAssistant(
            db, f"{collection}:view,query", models=[Parcel]
        )
        active = await assistant.call("query", {"collection": collection})
        assert [doc["label"] for doc in active["documents"]] == ["second"]

        all_rows = await assistant.call(
            "query", {"collection": collection, "with_deleted": True}
        )
        assert len(all_rows["documents"]) == 2

        without_models = LocalAssistant(db, f"{collection}:view,query")
        assert_refused(
            await without_models.call("query", {"collection": collection}),
            "no model",
        )


async def test_every_preset_for_query(shop: AsyncDatabase[Any]) -> None:
    seen: dict[str, bool] = {}
    for preset in PRESETS:
        grant = _preset_grant(preset)
        assistant = LocalAssistant(shop, grant)
        answer = await assistant.call(
            "query", {"collection": "orders", "limit": 1}
        )
        seen[preset.name] = bool(answer["ok"])
    assert seen == {
        "viewer": True,
        "editor": True,
        "guest": False,
        "analyst": True,
        "read-only-strict": True,
    }


async def test_rights_and_database_privileges_ceiling(
    shop: AsyncDatabase[Any],
) -> None:
    default = await LocalAssistant(shop).call(
        "query", {"collection": "customers"}
    )
    assert len(default["documents"]) == 2

    only_view = await LocalAssistant(shop, "orders:view").call(
        "query", {"collection": "orders"}
    )
    assert_refused(only_view)

    only_query = await LocalAssistant(shop, "orders:query").call(
        "query", {"collection": "orders"}
    )
    assert_refused(only_query)

    unlisted = await LocalAssistant(shop, READ).call(
        "query", {"collection": "customers"}
    )
    assert_refused(unlisted)

    wildcard = await LocalAssistant(shop, "*:view,query").call(
        "query", {"collection": "customers"}
    )
    assert len(wildcard["documents"]) == 2

    only_insert = Privileges(
        restricted=True, resources=(("", "", frozenset({"insert"})),)
    )
    ceiling = await LocalAssistant(shop, READ, privileges=only_insert).call(
        "query", {"collection": "orders"}
    )
    assert_refused(ceiling)

    denied = await LocalAssistant(
        shop, "*:view,query", exclude_names=("customers",)
    ).call("query", {"collection": "customers"})
    assert_refused(denied)

    allowed_only_orders = await LocalAssistant(
        shop, "*:view,query", select_names=("orders",)
    ).call("query", {"collection": "customers"})
    assert_refused(allowed_only_orders)


async def test_request_shape_and_unknown_argument_refusals(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ)
    cases: list[tuple[str, dict[str, Any]]] = [
        ("no way to ask", {}),
        (
            "two ways at once",
            {"collection": "orders", "code": 'frame("orders")'},
        ),
        ("empty collection name", {"collection": ""}),
        ("missing collection", {"collection": "nope"}),
        ("non-list pipeline", {"collection": "orders", "pipeline": "x"}),
        (
            "stage with two keys",
            {
                "collection": "orders",
                "pipeline": [{"$match": {}, "$limit": 1}],
            },
        ),
        ("limit zero", {"collection": "orders", "limit": 0}),
        ("boolean limit", {"collection": "orders", "limit": True}),
        ("string limit", {"collection": "orders", "limit": "5"}),
        (
            "unknown show kind",
            {"collection": "orders", "show": {"as": "pie"}},
        ),
        (
            "bars without y",
            {"collection": "orders", "show": {"as": "bars", "x": "status"}},
        ),
        (
            "table with axis",
            {"collection": "orders", "show": {"as": "table", "x": "status"}},
        ),
    ]
    for _title, request in cases:
        answer = await assistant.call("query", request)
        assert_refused(answer)

    unknown = await assistant.call(
        "query", {"collection": "orders", "filter": {"status": "paid"}}
    )
    assert_refused(unknown, "filter")

    await assistant.call(
        "saved",
        {
            "action": "save",
            "name": "all_orders",
            "collection": "orders",
            "pipeline": [],
        },
    )
    saved = await assistant.call("query", {"saved": "all_orders", "limit": 1})
    assert saved["count"] == 1
    assert saved["limit"] == 1

    recipe = await assistant.call(
        "query",
        {
            "recipe": "sample_docs",
            "args": {"collection": "orders"},
            "limit": 1,
        },
    )
    assert recipe["count"] == 1


async def test_gate_code_recipe_and_runtime_error_refusals(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, READ)
    gate_cases: list[dict[str, Any]] = [
        {
            "collection": "orders",
            "pipeline": [{"$match": {"$where": "this.total > 1"}}],
        },
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$addFields": {
                        "computed": {
                            "$function": {
                                "body": "function(){return 1}",
                                "args": [],
                                "lang": "js",
                            }
                        }
                    }
                }
            ],
        },
        {"collection": "orders", "pipeline": [{"$out": "copy"}]},
        {"collection": "orders", "pipeline": [{"$currentOp": {}}]},
        {"collection": "orders", "pipeline": [{"$notastage": {}}]},
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$lookup": {
                        "from": "customers",
                        "localField": "total",
                        "foreignField": "number",
                        "as": "joined",
                    }
                }
            ],
        },
        {"collection": "orders", "pipeline": [{"$limit": 1000}] * 26},
    ]
    for request in gate_cases:
        assert_refused(await assistant.call("query", request))

    writer = LocalAssistant(shop, "orders:view,query", "copy:view,query,add")
    assert_refused(
        await writer.call(
            "query", {"collection": "orders", "pipeline": [{"$out": "copy"}]}
        )
    )

    deep: dict[str, Any] = {"total": 1}
    for _ in range(20):
        deep = {"$and": [deep]}
    assert_refused(
        await assistant.call(
            "query", {"collection": "orders", "pipeline": [{"$match": deep}]}
        )
    )

    wide = {"$or": [{"total": i} for i in range(8000)]}
    assert_refused(
        await assistant.call(
            "query", {"collection": "orders", "pipeline": [{"$match": wide}]}
        )
    )

    code_cases = [
        {"code": "Nope.find()"},
        {"code": "(lambda: 1)()"},
        {"code": "f'{1}'"},
        {"code": 'frame("orders").__class__'},
        {"code": '__import__("os")'},
        {"code": 'frame("orders")' + " " * 4100},
    ]
    for request in code_cases:
        assert_refused(await assistant.call("query", request))

    recipe_and_saved_cases: list[dict[str, Any]] = [
        {"recipe": "nope"},
        {"recipe": "top_values", "args": {}},
        {"recipe": "top_values", "args": 5},
        {"saved": "nope"},
    ]
    for request in recipe_and_saved_cases:
        assert_refused(await assistant.call("query", request))

    div_zero = await assistant.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$project": {"ratio": {"$divide": [1, 0]}}}],
        },
    )
    assert_refused(div_zero, "the database refused the request")
    assert "zero" not in div_zero["error"]


async def test_scan_and_time_limits() -> None:
    async with scratch_database("mcp_scenario_query_limits") as db:
        await init_on(db, BigRow, skip_indexes=True)
        await db["big"].insert_many(
            [{"index": i, "text": "x" * 40} for i in range(60000)]
        )
        pipeline = [
            {"$group": {"_id": {"$toString": "$index"}, "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
        ]
        slow = LocalAssistant(
            db, "big:view,query", models=(BigRow,), max_time_ms=20
        )
        timed = await slow.call(
            "query", {"collection": "big", "pipeline": pipeline}
        )
        assert_refused(timed, "ran out of time")

        scan = LocalAssistant(
            db, "big:view,query", models=(BigRow,), max_scan_docs=100
        )
        full_scan = await scan.call(
            "query",
            {"collection": "big", "pipeline": [{"$match": {"text": "x"}}]},
        )
        assert_refused(full_scan, "full scan")

        limited = await scan.call(
            "query", {"collection": "big", "pipeline": [{"$limit": 5}]}
        )
        assert limited["ok"] is True
        assert limited["count"] == 5

        over_limit = await scan.call(
            "query", {"collection": "big", "pipeline": [{"$limit": 500}]}
        )
        assert_refused(over_limit, "full scan")

        indexed = await scan.call(
            "query",
            {
                "collection": "big",
                "pipeline": [{"$match": {"_id": {"$gt": 0}}}],
            },
        )
        assert indexed["ok"] is True


async def test_saved_queries_owner_isolation_and_revoked_rights(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    ann = LocalAssistant(shop, READ, store=store, owner="ann-id")
    bob = LocalAssistant(shop, READ, store=store, owner="bob-id")

    await ann.call(
        "saved",
        {
            "action": "save",
            "name": "mine",
            "collection": "orders",
            "pipeline": [],
        },
    )
    seen = await bob.call("query", {"saved": "mine"})
    missing = await bob.call("query", {"saved": "nobody"})
    assert_refused(seen)
    assert_refused(missing)
    assert seen["error"].replace("mine", "X") == missing["error"].replace(
        "nobody", "X"
    )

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
    lost = await ann.call("query", {"saved": "people"})
    assert_refused(lost)
