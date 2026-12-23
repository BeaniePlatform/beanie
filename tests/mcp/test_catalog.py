"""Feature tests for MCP resources and prompts exposed through the catalog."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights_patterns import Name
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.explore._store import ALL_COLLECTIONS
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

mcp = pytest.importorskip("mcp")
server_module = pytest.importorskip("beanie.platform.mcp._server")
exceptions = pytest.importorskip("mcp.shared.exceptions")

BIG = {
    "collection": "orders",
    "pipeline": [{"$match": {"amount": {"$gt": 20}}}],
}


class Order(Document):
    plan: str
    amount: int
    pin: str

    class Settings:
        name = "orders"


class Audit(Document):
    who: str

    class Settings:
        name = "audit"


MODELS: dict[str, type[Document]] = {"orders": Order, "audit": Audit}


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_cat") as db:
        await init_on(db, Order, Audit, skip_indexes=True)
        await db["orders"].insert_many(
            [
                {
                    "plan": "pro" if i % 2 else "free",
                    "amount": 10 * i,
                    "pin": "1",
                }
                for i in range(4)
            ]
        )
        await db["audit"].insert_one({"who": "x"})
        yield db


def _make(db: AsyncDatabase[Any], **policy: Any) -> tuple[Toolbox, Any]:
    toolbox = Toolbox(
        DataService(db, Policy(mode=Mode.READ_ONLY, **policy), models=MODELS)
    )
    return toolbox, server_module.build_server(toolbox, name="t", version="1")


async def _read_json(client: Any, uri: str) -> Any:
    result = await client.read_resource(uri)
    assert len(result.contents) == 1
    assert result.contents[0].mime_type == "application/json"
    return json.loads(result.contents[0].text)


async def test_server_lists_resources_and_templates(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox, server = _make(shop)
    toolbox.store.save("big", BIG, "large orders")
    async with mcp.Client(server) as client:
        listed = await client.list_resources()
        templates = await client.list_resource_templates()
    uris = {r.uri for r in listed.resources}
    assert {
        "beanie://query",
        "beanie://policy",
        "beanie://collections",
        "beanie://collection/orders",
        "beanie://saved/big",
        "beanie://recipe/top_values",
    } <= uris
    assert {t.uri_template for t in templates.resource_templates} == {
        "beanie://collection/{name}",
        "beanie://saved/{name}",
        "beanie://recipe/{name}",
    }
    saved = next(r for r in listed.resources if r.uri == "beanie://saved/big")
    assert saved.description == "large orders"


async def test_denied_collection_is_hidden_from_resources(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop, collections_deny=(Name("audit"),))
    async with mcp.Client(server) as client:
        listed = await client.list_resources()
        assert "beanie://collection/audit" not in {
            r.uri for r in listed.resources
        }
        with pytest.raises(exceptions.MCPError, match="audit"):
            await client.read_resource("beanie://collection/audit")


async def test_query_guide_and_policy_resources_are_readable(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        guide = await _read_json(client, "beanie://query")
        policy = await _read_json(client, "beanie://policy")
    assert guide["ok"] is True
    assert guide["gate"]
    assert policy["mode"] == "read-only"
    assert "limits" in policy


async def test_collection_resources_report_names_and_fields(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        listing = await _read_json(client, "beanie://collections")
        schema = await _read_json(client, "beanie://collection/orders")
    assert "orders" in {c["name"] for c in listing["collections"]}
    assert "plan" in json.dumps(schema)


async def test_saved_query_and_recipe_resources_are_readable(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox, server = _make(shop)
    toolbox.store.save("big", BIG, "large orders")
    async with mcp.Client(server) as client:
        saved = await _read_json(client, "beanie://saved/big")
        recipe = await _read_json(client, "beanie://recipe/top_values")
    assert saved["query"] == BIG
    assert recipe["name"] == "top_values"
    assert recipe["params"]


async def test_unknown_resource_uris_raise_mcp_error(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    cases = (
        ("beanie://nothing", "unknown resource 'beanie://nothing'"),
        ("beanie://saved/missing", "missing"),
        ("beanie://recipe/missing", "missing"),
        ("beanie://collection/missing", "missing"),
        (
            "http://example.com/x",
            "unknown resource 'http://example.com/x'; resources start with beanie://",
        ),
    )
    async with mcp.Client(server) as client:
        for uri, expected in cases:
            with pytest.raises(exceptions.MCPError) as raised:
                await client.read_resource(uri)
            assert expected in str(raised.value)


async def test_prompts_are_built_from_recipes_plus_explore(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox, server = _make(shop)
    async with mcp.Client(server) as client:
        listed = await client.list_prompts()
    by_name = {p.name: p for p in listed.prompts}
    assert set(toolbox.recipes.names()) <= set(by_name)
    assert "explore" in by_name
    top = by_name["top_values"]
    assert {a.name for a in top.arguments} == {
        p.name for p in toolbox.recipes.get("top_values").params
    }
    required = {a.name for a in top.arguments if a.required}
    assert required == {
        p.name for p in toolbox.recipes.get("top_values").params if p.required
    }


async def test_recipe_prompt_formats_numeric_arguments_as_integers(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        args = {"collection": "orders", "field": "amount", "n": "3"}
        result = await client.get_prompt("top_values", args)
    text = result.messages[0].content.text
    assert result.messages[0].role == "user"
    assert "query" in text
    assert '"recipe": "top_values"' in text
    assert '"n": 3' in text


async def test_prompt_with_invalid_argument_or_unknown_name_errors(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        with pytest.raises(exceptions.MCPError) as bad_num:
            await client.get_prompt(
                "top_values",
                {"collection": "orders", "field": "amount", "n": "many"},
            )
        assert "'n' must be a whole number, got 'many'" in str(bad_num.value)
        with pytest.raises(exceptions.MCPError) as unknown:
            await client.get_prompt("no_such_prompt", {})
        assert "no prompt 'no_such_prompt'" in str(unknown.value)


async def test_explore_prompt_names_collection_and_describe(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        result = await client.get_prompt("explore", {"collection": "orders"})
    text = result.messages[0].content.text
    assert "orders" in text
    assert "describe" in text


async def test_server_advertises_resources_and_prompts_capabilities(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        capabilities = client.server_capabilities
    assert capabilities.resources is not None
    assert capabilities.prompts is not None


async def test_explore_prompt_requires_collection_argument(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        with pytest.raises(exceptions.MCPError, match="collection"):
            await client.get_prompt("explore", {})


class _FailingToolbox(Toolbox):
    async def call(
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"ok": False, "error": "the policy could not be read"}


async def test_resource_failure_without_hint_surfaces_error_text(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox = _FailingToolbox(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS)
    )
    server = server_module.build_server(toolbox, name="t", version="1")
    async with mcp.Client(server) as client:
        with pytest.raises(
            exceptions.MCPError, match="the policy could not be read"
        ) as raised:
            await client.read_resource("beanie://policy")
    assert "hint" not in str(raised.value)


async def test_prompt_missing_required_argument_explains_what_is_missing(
    shop: AsyncDatabase[Any],
) -> None:
    _, server = _make(shop)
    async with mcp.Client(server) as client:
        with pytest.raises(exceptions.MCPError) as raised:
            await client.get_prompt("top_values", {"collection": "orders"})
    assert "recipe 'top_values' needs 'field'" in str(raised.value)


async def test_resources_list_only_saved_queries_owned_by_reader(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox = Toolbox(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS),
        owner_name="bob",
        owner="bob",
    )
    server = server_module.build_server(toolbox, name="t", version="1")
    await toolbox.store.asave(
        "ann_q", BIG, "private", user="ann", on=ALL_COLLECTIONS
    )
    await toolbox.store.asave(
        "bob_q", BIG, "mine", user="bob", on=ALL_COLLECTIONS
    )
    async with mcp.Client(server) as client:
        listed = await client.list_resources()
    uris = {str(r.uri) for r in listed.resources}
    assert "beanie://saved/bob_q" in uris
    assert "beanie://saved/ann_q" not in uris


class _RefusingDescribe(Toolbox):
    async def call(
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        await asyncio.sleep(0)
        return {
            "ok": False,
            "error": "the database could not be described",
            "hint": "Ask an administrator for the right to view collections.",
        }


async def test_a_refused_describe_makes_the_resource_list_an_error_with_text_and_hint(
    shop: AsyncDatabase[Any],
) -> None:
    toolbox = _RefusingDescribe(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS)
    )
    server = server_module.build_server(toolbox, name="t", version="1")
    async with mcp.Client(server) as client:
        with pytest.raises(exceptions.MCPError) as raised:
            await client.list_resources()
    assert "the database could not be described" in str(raised.value)
    assert "Ask an administrator for the right to view collections." in str(
        raised.value
    )


async def test_listing_resources_still_writes_the_audit_events_of_describe(
    shop: AsyncDatabase[Any],
) -> None:
    audit = MemoryAudit()
    toolbox = Toolbox(
        DataService(
            shop, Policy(mode=Mode.READ_ONLY), audit=audit, models=MODELS
        )
    )
    server = server_module.build_server(toolbox, name="t", version="1")
    async with mcp.Client(server) as client:
        await client.list_resources()
    assert "estimated_count" in [event.operation for event in audit.events]
