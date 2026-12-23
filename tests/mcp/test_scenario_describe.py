"""Product scenarios for MCP `describe` and the protocol overview (resources, templates, prompts, tools)."""

from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import Sensitive
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant as _LocalAssistant
from tests.support.mcp import assert_refused

pytestmark = pytest.mark.scenario

mcp = pytest.importorskip("mcp")


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    status: str
    total: int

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


class CardPart(BaseModel):
    pan: Sensitive[str]
    brand: str


class Guest(Document):
    name: str
    mail: Sensitive[str]
    cards: list[CardPart] = []


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_scenario_describe") as db:
        await init_on(db, *MODELS, skip_indexes=True)
        await db["orders"].insert_many(
            [
                {"status": "paid" if i % 2 else "new", "total": 10 * (i + 1)}
                for i in range(4)
            ]
        )
        await db["customers"].insert_many([{"name": "ann"}])
        await db["orders"].create_index("status")
        yield db


# -- describe -----------------------------------------------------------------


async def test_describe_database_and_collection_pages(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, "orders:view,query", "customers:view")
    default = await assistant.call("describe", {})
    assert default["ok"] is True
    assert [c["name"] for c in default["collections"]] == [
        "customers",
        "orders",
    ]
    assert default["collections"][0]["can"] == ["aggregate", "read"]
    assert default["collections"][1]["can"] == ["aggregate", "read"]

    explicit = await assistant.call("describe", {"topic": "database"})
    assert explicit["collections"] == default["collections"]

    collection = await assistant.call(
        "describe", {"topic": "collection", "collection": "orders"}
    )
    assert collection["ok"] is True
    fields = {f["path"]: f for f in collection["fields"]}
    assert fields["status"]["types"] == ["string"]
    assert "total" in fields
    assert any("status" in str(idx) for idx in collection["indexes"])


async def test_describe_query_code_recipes_policy_and_saved_topics(
    shop: AsyncDatabase[Any],
) -> None:
    assistant = LocalAssistant(shop, "orders:view,query")

    query_topic = await assistant.call("describe", {"topic": "query"})
    assert "gate" in query_topic

    code_topic = await assistant.call("describe", {"topic": "code"})
    assert "signatures" in code_topic

    recipes = await assistant.call("describe", {"topic": "recipes"})
    assert "top_values" in [r["name"] for r in recipes["recipes"]]

    one_recipe = await assistant.call(
        "describe", {"topic": "recipes", "recipe": "top_values"}
    )
    assert one_recipe["ok"] is True

    policy = await assistant.call("describe", {"topic": "policy"})
    assert policy["limits"]["default_limit"] == 20

    saved = await assistant.call("describe", {"topic": "saved"})
    assert saved["queries"] == []


async def test_describe_with_models_lists_models_and_fields() -> None:
    async with scratch_database("mcp_scenario_describe_models") as db:
        await init_on(db, Guest)
        await Guest(
            name="ann",
            mail=Sensitive("ann@x.io"),
            cards=[CardPart(pan=Sensitive("4111"), brand="visa")],
        ).insert()
        collection = Guest.beanie_model.settings.name
        assert collection is not None
        assistant = LocalAssistant(
            db, f"{collection}:view,query", models=[Guest]
        )

        database = await assistant.call("describe", {})
        assert "models" not in database
        listed = await assistant.call("describe", {"topic": "models"})
        assert [row["model"] for row in listed["models"]] == ["Guest"]

        page = await assistant.call(
            "describe", {"topic": "collection", "collection": collection}
        )
        fields = {f["path"]: f for f in page["fields"]}
        assert fields["mail"]["types"] == ["string"]
        assert "hidden_fields" not in page


async def test_describe_rights_and_refusals(shop: AsyncDatabase[Any]) -> None:
    only_orders = LocalAssistant(shop, "orders:view")
    listed = await only_orders.call("describe", {})
    assert [c["name"] for c in listed["collections"]] == ["orders"]

    hidden = await only_orders.call(
        "describe", {"topic": "collection", "collection": "customers"}
    )
    missing = await only_orders.call(
        "describe", {"topic": "collection", "collection": "nope"}
    )
    assert_refused(hidden)
    assert_refused(missing)

    no_view = LocalAssistant(shop, "orders:query")
    assert_refused(
        await no_view.call(
            "describe", {"topic": "collection", "collection": "orders"}
        )
    )

    assistant = LocalAssistant(shop, "orders:view,query")
    refusal_cases: list[dict[str, Any]] = [
        {"topic": "nope"},
        {"topic": "colection"},
        {"topic": "collection"},
        {"topic": "recipes", "recipe": "nope"},
        {"reveal": "orders.status"},
        {"reveal": ["orders.status"]},
    ]
    for request in refusal_cases:
        assert_refused(await assistant.call("describe", request))


# -- protocol overview --------------------------------------------------------


async def test_protocol_client_lists_resources_templates_prompts_and_tools(
    shop: AsyncDatabase[Any],
) -> None:
    from beanie.platform.mcp import _server as server_module

    assistant = LocalAssistant(shop, "orders:view,query")
    await assistant.call(
        "saved",
        {
            "action": "save",
            "name": "all_orders",
            "collection": "orders",
            "pipeline": [],
        },
    )
    server = server_module.build_server(
        assistant.box, name="beanie", version="3"
    )
    async with mcp.Client(server) as client:
        resources = await client.list_resources()
        templates = await client.list_resource_templates()
        prompts = await client.list_prompts()
        tools = await client.list_tools()

    uris = sorted(str(r.uri) for r in resources.resources)
    kinds = sorted(t.uri_template for t in templates.resource_templates)
    prompt_names = sorted(p.name for p in prompts.prompts)
    assert any(u.startswith("beanie://") for u in uris + kinds)
    assert "explore" in prompt_names
    assert [t.name for t in tools.tools] == [
        "describe",
        "query",
        "saved",
    ]
