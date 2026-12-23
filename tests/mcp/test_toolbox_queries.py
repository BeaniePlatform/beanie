"""Feature tests for MCP query tool: pipelines, recipes, code queries, id_type wiring, and read-only guarantees."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from bson import ObjectId
from jsonschema import Draft202012Validator
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights_patterns import Name, Prefix
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._code import read_code
from beanie.platform.explore._store import ALL_COLLECTIONS, EVERYONE
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._runtime import open_toolbox
from beanie.platform.mcp._toolbox import CODE_HELP, Toolbox
from tests.support.database import init_on, scratch_database, server_dsn

pytestmark = pytest.mark.feature

SAVING_ARGUMENTS = ("save_as",)
SAMPLE_HEX_ID = "507f1f77bcf86cd799439011"


class Order(Document):
    customer: str
    plan: str
    amount: int
    password: str

    class Settings:
        name = "orders"


class Note(Document):
    text: str

    class Settings:
        name = "notes"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_queries") as database:
        await init_on(database, Order, Note, skip_indexes=True)
        await database["orders"].insert_many(
            [
                {
                    "customer": f"customer_{i}",
                    "plan": "pro" if i % 2 else "free",
                    "amount": 10 * (i + 1),
                    "password": f"secret_{i}",
                }
                for i in range(6)
            ]
        )
        await database["orders"].create_index("plan")
        await database["notes"].insert_many(
            [{"text": "first"}, {"text": "second"}]
        )
        yield database


MODELS = {"orders": Order, "notes": Note}


def make_toolbox(
    database: AsyncDatabase[Any],
    mode: Mode = Mode.READ_ONLY,
    **options: Any,
) -> tuple[Toolbox, MemoryAudit]:
    audit = MemoryAudit()
    service = DataService(
        database, Policy(mode=mode, **options), audit=audit, models=MODELS
    )
    return Toolbox(service), audit


def validator_of(box: Toolbox, tool_name: str) -> Draft202012Validator:
    tool = next(t for t in box.tools() if t.name == tool_name)
    Draft202012Validator.check_schema(tool.schema)
    return Draft202012Validator(tool.schema)


# --------------------------------------------------------------- pipelines


async def test_run_a_query(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [
                {"$group": {"_id": "$plan", "total": {"$sum": "$amount"}}},
                {"$sort": {"_id": 1}},
            ],
        },
    )
    assert result["ok"] is True
    assert result["documents"] == [
        {"_id": "free", "total": 10 + 30 + 50},
        {"_id": "pro", "total": 20 + 40 + 60},
    ]
    assert result["exact"] is True
    assert result["query"]["pipeline"]
    assert result["query"]["collection"] == "orders"


async def test_dates_in_a_query_are_extended_json(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [
                {"$limit": 1},
                {
                    "$project": {
                        "_id": 0,
                        "day": {
                            "$dateToString": {
                                "date": {"$date": "2024-01-31T00:00:00Z"},
                                "format": "%Y-%m-%d",
                            }
                        },
                    }
                },
            ],
        },
    )
    assert result["ok"] is True
    assert result["documents"] == [{"day": "2024-01-31"}]


async def test_the_query_tool_hands_show_back_to_the_client(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    show = {"as": "bars", "x": "_id", "y": "total"}
    result = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [
                {"$group": {"_id": "$plan", "total": {"$sum": "$amount"}}}
            ],
            "show": show,
        },
    )
    assert result["ok"] is True
    assert result["query"]["show"] == show
    assert len(result["documents"]) == 2
    bad = await box.call(
        "query", {"collection": "orders", "show": {"as": "pie"}}
    )
    assert bad["ok"] is False
    assert "table, documents, bars, line" in bad["error"]


async def test_run_a_recipe(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query",
        {
            "recipe": "top_values",
            "args": {"collection": "orders", "field": "plan"},
        },
    )
    assert result["ok"] is True
    assert {d["value"]: d["count"] for d in result["documents"]} == {
        "free": 3,
        "pro": 3,
    }


async def test_the_arguments_of_a_recipe_must_be_an_object(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    answer = await box.call(
        "query", {"recipe": "top_values", "args": "not an object"}
    )
    assert answer["ok"] is False
    assert "'args' must be an object" in answer["error"]


async def test_exactly_one_way_of_naming_the_query(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    for arguments in (
        {},
        {"collection": "orders", "recipe": "recent"},
        {"collection": "orders", "saved": "x"},
    ):
        result = await box.call("query", arguments)
        assert result["ok"] is False
        assert "one of" in result["error"]


async def test_plan_only_shows_the_pipeline_without_running(
    shop: AsyncDatabase[Any],
) -> None:
    box, audit = make_toolbox(shop)
    result = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$count": "n"}],
            "plan_only": True,
        },
    )
    assert result["ok"] is True
    assert result["query"]["pipeline"] == [{"$count": "n"}]
    assert "documents" not in result
    assert result["cost"]["scan"] in ("collection", "index", "unknown")
    operations = [event.operation for event in audit.events]
    assert "explain" in operations
    assert "aggregate" not in operations


async def test_save_and_reuse_a_query(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    saved = await box.call(
        "saved",
        {
            "action": "save",
            "name": "pro_orders",
            "collection": "orders",
            "pipeline": [{"$match": {"plan": "pro"}}],
            "description": "orders on the pro plan",
        },
    )
    assert saved["ok"] is True
    by_name = await box.call("query", {"saved": "pro_orders"})
    assert len(by_name["documents"]) == 3
    assert by_name["query"]["pipeline"] == [{"$match": {"plan": "pro"}}]


async def test_a_bad_query_comes_back_with_a_hint(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query", {"collection": "orders", "pipeline": [{"$match": {}, "x": 1}]}
    )
    assert result["ok"] is False
    assert "pipeline[0]" in result["error"]
    assert result["hint"]


async def test_an_unknown_stage_comes_back_as_the_server_says(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query", {"collection": "orders", "pipeline": [{"$gruop": {}}]}
    )
    assert result["ok"] is False
    assert "$gruop" in result["error"]
    assert "unknown" in result["error"]
    assert "aggregation stages" in result["hint"]


async def test_policy_refusals_come_back_as_answers(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query",
        {"collection": "orders", "pipeline": [{"$match": {"$where": "1"}}]},
    )
    assert result["ok"] is False
    assert "JavaScript" in result["error"]


async def test_the_regex_switch_holds_in_the_query_tool(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop, allow_regex=False)
    for condition in (
        {"$regex": "^customer_1"},
        {"$regularExpression": {"pattern": "^customer_1", "options": ""}},
    ):
        result = await box.call(
            "query",
            {
                "collection": "orders",
                "pipeline": [{"$match": {"customer": condition}}],
            },
        )
        assert result["ok"] is False
        assert "regex" in result["error"]


def test_there_is_no_raw_setting_any_more() -> None:
    policy_cls: Any = Policy
    with pytest.raises(TypeError):
        policy_cls(raw=True)


async def test_a_field_is_shown_when_nobody_listed_it(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("query", {"collection": "orders", "limit": 2})
    assert all("password" in doc for doc in result["documents"])
    described = await box.call(
        "describe", {"topic": "collection", "collection": "orders"}
    )
    fields = {f["path"]: f for f in described["fields"]}
    assert "sensitive" not in fields["password"]


async def test_string_ids_work_after_the_schema_is_known(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    first = await box.call("query", {"collection": "orders", "limit": 1})
    identifier = first["documents"][0]["_id"]
    found = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$match": {"_id": identifier}}],
        },
    )
    assert len(found["documents"]) == 1


# ----------------------------------------------------------- id_type wiring


class TextTag(Document):
    id: str
    name: str

    class Settings:
        name = "text_tags"


class ObjectTag(Document):
    name: str

    class Settings:
        name = "object_tags"


async def _query_tag_names(
    database: AsyncDatabase[Any], collection: str, model: type[Document]
) -> list[str]:
    await init_on(database, model, skip_indexes=True)
    async with open_toolbox(
        server_dsn(), database.name, McpConfig(), models=[model]
    ) as box:
        answer = await box.call(
            "query",
            {
                "collection": collection,
                "pipeline": [{"$match": {"_id": SAMPLE_HEX_ID}}],
            },
        )
    return [doc["name"] for doc in answer["documents"]]


async def test_the_id_type_of_the_model_reaches_the_tools() -> None:
    async with scratch_database("mcp_id_type") as database:
        await database["text_tags"].insert_one(
            {"_id": SAMPLE_HEX_ID, "name": "text"}
        )
        await database["object_tags"].insert_one(
            {"_id": ObjectId(SAMPLE_HEX_ID), "name": "oid"}
        )
        assert await _query_tag_names(database, "text_tags", TextTag) == [
            "text"
        ]
        assert await _query_tag_names(database, "object_tags", ObjectTag) == [
            "oid"
        ]


# -------------------------------------------------------- read-only query


def test_no_read_only_tool_has_an_argument_that_saves(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop, Mode.FULL)
    for tool in box.tools():
        property_names = tool.schema.get("properties", {})
        if any(name in property_names for name in SAVING_ARGUMENTS):
            assert tool.writes, f"{tool.name} saves but is announced read only"


def test_the_saved_tool_is_announced_as_writing(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop, Mode.FULL)
    by_name = {tool.name: tool for tool in box.tools()}
    assert by_name["saved"].writes is True
    assert by_name["query"].writes is False


async def test_query_with_save_as_refuses_and_says_where_to_save(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    answer = await box.call(
        "query", {"collection": "orders", "pipeline": [], "save_as": "all"}
    )
    assert answer["ok"] is False
    assert "save_as" in answer["error"]
    assert "tool 'saved'" in answer["hint"]
    assert "action 'save'" in answer["hint"]
    listed = await box.call("saved", {"action": "list"})
    assert "all" not in str(listed)


async def test_the_saved_tool_keeps_a_query(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    kept = await box.call(
        "saved",
        {
            "action": "save",
            "name": "all",
            "collection": "orders",
            "pipeline": [],
        },
    )
    assert kept["ok"] is True
    listed = await box.call("saved", {"action": "list"})
    assert "all" in str(listed)


# -------------------------------------------------------------------- code


async def test_run_code_that_names_the_collection(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query",
        {
            "code": 'frame("orders").group_by("plan")'
            '.agg(total=Sum("amount")).sort("plan")'
        },
    )
    assert result["ok"] is True, result
    assert result["documents"] == [
        {"plan": "free", "total": 10 + 30 + 50},
        {"plan": "pro", "total": 20 + 40 + 60},
    ]
    assert result["query"]["collection"] == "orders"
    assert result["query"]["pipeline"]
    assert result["exact"] is True


async def test_code_takes_limit_and_show_like_a_pipeline_does(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query",
        {
            "code": 'frame("orders").sort("amount")',
            "limit": 2,
            "show": {"as": "table"},
        },
    )
    assert result["ok"] is True
    assert len(result["documents"]) == 2
    assert result["query"]["show"] == {"as": "table"}


async def test_code_that_is_not_allowed_comes_back_with_a_hint(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("query", {"code": "__import__('os').system('x')"})
    assert result["ok"] is False
    assert "not allowed" in result["error"]
    assert result["hint"]


async def test_the_gate_still_holds_for_code(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query", {"code": 'frame("orders").filter({"$where": "1"})'}
    )
    assert result["ok"] is False
    assert "JavaScript" in result["error"]

    denied_box, _ = make_toolbox(
        shop, collections_deny=(Name("notes"), Prefix("system."))
    )
    denied = await denied_box.call("query", {"code": 'frame("notes")'})
    assert denied["ok"] is False
    assert "notes" in denied["error"]
    assert "not available" in denied["error"]
    assert "collections" in denied["hint"]


async def test_code_can_be_saved_as_a_pipeline_and_run_again(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    saved = await box.call(
        "saved",
        {
            "action": "save",
            "name": "pro_code",
            "code": 'frame("orders").filter({"plan": "pro"})',
        },
    )
    assert saved["ok"] is True
    entry = box.store.get("pro_code", user=EVERYONE, on=ALL_COLLECTIONS)
    assert entry is not None
    assert entry["pipeline"] == [{"$match": {"plan": "pro"}}]
    again = await box.call("query", {"saved": "pro_code"})
    assert len(again["documents"]) == 3


async def test_one_way_of_naming_the_query_includes_code(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query", {"code": 'frame("orders")', "collection": "orders"}
    )
    assert result["ok"] is False
    assert "one of" in result["error"]


def test_the_query_schema_has_code(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    check = validator_of(box, "query")
    assert check.is_valid({"code": 'frame("orders")'})
    assert not check.is_valid({"code": 5})


async def test_describe_says_how_to_write_code(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("describe", {"topic": "query"})
    assert "never run" in result["code"]["what"]
    assert "col(" in result["code"]["allowed"]
    assert read_code(result["code"]["example"]).pipeline


async def test_the_answer_carries_the_python_for_a_pipeline(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$match": {"plan": "pro"}}, {"$limit": 2}],
        },
    )
    assert (
        result["python"] == 'frame("orders").filter({"plan": "pro"}).limit(2)'
    )
    assert read_code(result["python"]).pipeline == result["query"]["pipeline"]


async def test_the_answer_to_code_carries_the_code_back(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    code = 'frame("orders").limit(1)'
    result = await box.call("query", {"code": code})
    assert result["python"] == code


async def test_plan_only_carries_the_python_too(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$limit": 1}],
            "plan_only": True,
        },
    )
    assert result["python"] == 'frame("orders").limit(1)'


def test_the_code_help_lists_the_fill_densify_and_moving_average_names() -> (
    None
):
    for word in ("forward_fill", "backward_fill", "densify", "ExpMovingAvg"):
        assert word in CODE_HELP["allowed"] + CODE_HELP["windows"], word
