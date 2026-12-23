"""Feature tests for the MCP toolbox: tool registry, describe, saved queries, code generation, and auditing."""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie._rights_patterns import Name, Prefix
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._code import read_code
from beanie.platform.explore._spec import parse_query
from beanie.platform.mcp._toolbox import EXAMPLES, Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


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
    async with scratch_database("mcp_toolbox") as database:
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
    *,
    privileges: Privileges | None = None,
    **options: Any,
) -> tuple[Toolbox, MemoryAudit]:
    audit = MemoryAudit()
    service = DataService(
        database,
        Policy(mode=mode, **options),
        audit=audit,
        privileges=privileges,
        models=MODELS,
    )
    return Toolbox(service), audit


def tool_names(box: Toolbox) -> list[str]:
    return [tool.name for tool in box.tools()]


def validator_of(box: Toolbox, tool_name: str) -> Draft202012Validator:
    tool = next(t for t in box.tools() if t.name == tool_name)
    Draft202012Validator.check_schema(tool.schema)
    return Draft202012Validator(tool.schema)


class FailingDescribeToolbox(Toolbox):
    async def _describe(self, arguments: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("secret internal detail")


# ------------------------------------------------------------------- tools


def test_the_query_tool_describes_the_query_in_its_schema(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    check = validator_of(box, "query")
    assert check.is_valid(
        {"collection": "orders", "pipeline": [{"$limit": 5}], "limit": 5}
    )
    assert check.is_valid({"recipe": "top_values", "args": {}})
    assert not check.is_valid({"collection": "orders", "limit": 0})
    assert not check.is_valid({"collection": "orders", "pipeline": "nope"})
    assert not check.is_valid({"collection": "orders", "pipeline": [1]})


def test_the_query_tool_says_the_rules_of_the_gate_in_a_few_lines(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    tool = next(t for t in box.tools() if t.name == "query")
    text = tool.description
    assert len(text) < 1500
    for word in ("pipeline", "$date", "JavaScript", "$out"):
        assert word in text


def test_the_saved_tool_describes_the_query_in_its_schema(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    check = validator_of(box, "saved")
    assert check.is_valid(
        {
            "action": "save",
            "name": "recent_orders",
            "collection": "orders",
            "pipeline": [{"$limit": 5}],
        }
    )
    assert not check.is_valid(
        {
            "action": "save",
            "name": "recent_orders",
            "pipeline": {"$match": {}},
        }
    )


def test_read_only_boxes_have_no_change_tool(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    assert tool_names(box) == ["describe", "query", "saved"]


def test_writable_boxes_have_the_change_tool(
    shop: AsyncDatabase[Any],
) -> None:
    no_delete_box, _ = make_toolbox(shop, Mode.NO_DELETE)
    full_box, _ = make_toolbox(shop, Mode.FULL)
    assert "change" in tool_names(no_delete_box)
    assert "change" in tool_names(full_box)


def test_every_tool_has_a_description_and_a_schema(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop, Mode.FULL)
    for tool in box.tools():
        assert len(tool.description) > 40
        assert tool.schema["type"] == "object"
        json.dumps(tool.schema)


async def test_unknown_tools_and_bad_arguments_are_answers(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("nope", {})
    assert result["ok"] is False
    assert "there is no tool 'nope'" in result["error"]
    assert "describe" in result["hint"]
    result = await box.call("describe", "not an object")
    assert result["ok"] is False
    assert "must be an object" in result["error"]
    assert "topic" in result["hint"]


async def test_the_change_tool_is_not_callable_in_read_only(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    before = await shop["notes"].count_documents({})
    result = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "notes",
            "documents": [{}],
        },
    )
    assert result["ok"] is False
    assert "there is no tool 'change'" in result["error"]
    assert "describe" in result["hint"]
    assert await shop["notes"].count_documents({}) == before


async def test_a_bug_in_a_tool_is_reported_by_kind_only(
    shop: AsyncDatabase[Any],
) -> None:
    service = DataService(
        shop,
        Policy(mode=Mode.READ_ONLY),
        audit=MemoryAudit(),
        models=MODELS,
    )
    box = FailingDescribeToolbox(service)
    answer = await box.call("describe", {})
    assert answer["ok"] is False
    assert "RuntimeError" in answer["error"]
    assert "secret internal detail" not in str(answer)


# ---------------------------------------------------------------- describe


async def test_describe_the_database(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("describe", {})
    assert result["ok"] is True
    by_name = {c["name"]: c for c in result["collections"]}
    assert by_name["orders"]["documents"] == 6
    assert "read" in by_name["orders"]["can"]
    assert "insert" not in by_name["orders"]["can"]
    assert result["mode"] == "read-only"
    assert "recipes" in result


async def test_describe_a_collection(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call(
        "describe", {"topic": "collection", "collection": "orders"}
    )
    assert result["ok"] is True
    fields = {f["path"]: f for f in result["fields"]}
    assert fields["amount"]["types"] == ["int"]
    assert fields["plan"]["presence"] == pytest.approx(1.0)
    assert "sensitive" not in fields["password"]
    assert result["documents"] == 6
    assert any(i["name"] == "plan_1" for i in result["indexes"])
    assert result["id_type"] == ["objectId"]


async def test_describe_needs_a_collection_name(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("describe", {"topic": "collection"})
    assert result["ok"] is False
    assert "collection" in result["error"]


async def test_describe_a_missing_or_denied_collection(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(
        shop, collections_deny=(Name("notes"), Prefix("system."))
    )
    denied = await box.call(
        "describe", {"topic": "collection", "collection": "notes"}
    )
    assert denied["ok"] is False
    assert "there is no collection 'notes'" in denied["error"]
    assert "orders" in denied["hint"]

    missing = await box.call(
        "describe", {"topic": "collection", "collection": "nowhere"}
    )
    assert missing["ok"] is False
    assert "there is no collection 'nowhere'" in missing["error"]
    assert "orders" in missing["hint"]

    listed = await box.call("describe", {})
    assert [c["name"] for c in listed["collections"]] == ["orders"]


async def test_describe_how_to_query(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("describe", {"topic": "query"})
    assert "collection" in result["shape"]
    assert "pipeline" in result["shape"]
    assert "$date" in result["shape"]
    assert any("JavaScript" in rule for rule in result["gate"])
    assert any("$out" in rule for rule in result["gate"])
    assert result["examples"]
    for example in result["examples"]:
        assert set(example["query"]) <= {"collection", "pipeline", "limit"}


async def test_describe_code_lists_the_window_forms_and_they_read(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("describe", {"topic": "query"})
    help_ = result["code"]
    for form in ("running", "Rows(", "Range(", "unit="):
        assert form in help_["windows"]
    assert read_code(help_["windows_example"]).pipeline
    assert any("row with 0" in note for note in result["notes"])


def test_the_examples_are_valid_queries() -> None:
    for example in EXAMPLES:
        assert parse_query(example["query"]).pipeline


async def test_the_old_topic_name_is_not_kept(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("describe", {"topic": "language"})
    assert result["ok"] is False
    assert "query" in result["hint"]


async def test_describe_recipes_and_one_recipe(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("describe", {"topic": "recipes"})
    assert any(r["name"] == "top_values" for r in result["recipes"])
    one = await box.call(
        "describe", {"topic": "recipes", "recipe": "top_values"}
    )
    assert [p["name"] for p in one["params"]] == ["collection", "field", "n"]


async def test_describe_lists_the_saved_queries(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    assert (await box.call("describe", {"topic": "saved"}))["queries"] == []
    box.store.save("big", {"collection": "orders", "pipeline": []}, "all")
    listed = (await box.call("describe", {"topic": "saved"}))["queries"]
    assert [q["name"] for q in listed] == ["big"]


async def test_describe_the_policy(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop, max_limit=50, default_limit=10)
    result = await box.call("describe", {"topic": "policy"})
    assert result["mode"] == "read-only"
    assert result["limits"]["max_limit"] == 50
    assert "raw_stages" not in result


async def test_the_policy_says_what_is_known_about_privileges(
    shop: AsyncDatabase[Any],
) -> None:
    default_box, _ = make_toolbox(shop)
    assert (await default_box.call("describe", {"topic": "policy"}))[
        "privileges"
    ].startswith("not restricted")

    failed_box, _ = make_toolbox(shop, privileges=Privileges(failed=True))
    assert (await failed_box.call("describe", {"topic": "policy"}))[
        "privileges"
    ].startswith("unknown")

    restricted_box, _ = make_toolbox(
        shop, privileges=Privileges(restricted=True)
    )
    assert (await restricted_box.call("describe", {"topic": "policy"}))[
        "privileges"
    ].startswith("restricted")


async def test_unknown_topics_list_the_known_ones(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    result = await box.call("describe", {"topic": "weather"})
    assert result["ok"] is False
    assert "collection" in result["hint"]


# ------------------------------------------------------------------- saved


async def test_saved_queries_can_be_listed_shown_and_deleted(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    await box.call(
        "saved",
        {
            "action": "save",
            "name": "recent_orders",
            "recipe": "recent",
            "args": {"collection": "orders", "field": "amount"},
            "description": "newest",
        },
    )
    listed = await box.call("saved", {"action": "list"})
    assert [q["name"] for q in listed["queries"]] == ["recent_orders"]
    shown = await box.call(
        "saved", {"action": "show", "name": "recent_orders"}
    )
    assert shown["query"]["collection"] == "orders"
    deleted = await box.call(
        "saved", {"action": "delete", "name": "recent_orders"}
    )
    assert deleted["ok"] is True
    assert (await box.call("saved", {"action": "list"}))["queries"] == []


async def test_saved_actions_are_checked(shop: AsyncDatabase[Any]) -> None:
    box, _ = make_toolbox(shop)
    bad_action = await box.call("saved", {"action": "dance"})
    assert bad_action["ok"] is False
    assert "unknown action 'dance'" in bad_action["error"]
    assert "list" in bad_action["hint"]

    missing = await box.call("saved", {"action": "show", "name": "missing"})
    assert missing["ok"] is False
    assert "no saved query 'missing'" in missing["error"]
    assert "Saved queries" in missing["hint"]


# ------------------------------------------------------------------- audit


async def test_every_call_is_audited(shop: AsyncDatabase[Any]) -> None:
    box, audit = make_toolbox(shop)
    await box.call(
        "query", {"collection": "orders", "pipeline": [{"$count": "n"}]}
    )
    operations = [event.operation for event in audit.events]
    assert "aggregate" in operations


async def test_query_warns_on_unknown_fields_in_group_and_sort(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    grouped = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [
                {"$group": {"_id": "$plan", "rev": {"$sum": "$revenue"}}}
            ],
        },
    )
    assert grouped["ok"] is True
    assert any("revenue" in w for w in grouped["warnings"])

    sorted_res = await box.call(
        "query",
        {
            "collection": "orders",
            "pipeline": [{"$sort": {"amnt": -1}}],
        },
    )
    assert sorted_res["ok"] is True
    assert any(
        "amnt" in w and "did you mean 'amount'?" in w
        for w in sorted_res["warnings"]
    )


def test_saved_tool_description_clarifies_delete_only_removes_saved_queries(
    shop: AsyncDatabase[Any],
) -> None:
    box, _ = make_toolbox(shop)
    saved_tool = next(t for t in box.tools() if t.name == "saved")
    desc = saved_tool.description.lower()
    assert "saved query definitions only" in desc
    assert "does not modify or delete documents" in desc
    action_desc = saved_tool.schema["properties"]["action"][
        "description"
    ].lower()
    assert "saved query" in action_desc
    assert "never documents" in action_desc
