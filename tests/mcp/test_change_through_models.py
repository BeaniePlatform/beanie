"""The `change` tool writes through the models of the server.

Restore, a refusal for a collection without a model, and the text of a refused
document.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.feature


class Crate(Document):
    label: str
    weight: int = 0

    class Settings:
        name = "mcp_crates"
        use_soft_delete = True


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_through_models") as db:
        await init_on(db, Crate)
        await db["mcp_bare"].insert_one({"label": "a"})
        await Crate(label="one").insert()
        yield db


GRANT = "mcp_crates:view,query,add,change,delete"


async def test_the_operations_include_restore_with_the_delete_right(
    shop: AsyncDatabase[Any],
) -> None:
    assert "mcp_crates" in await shop.list_collection_names()
    full = LocalAssistant(shop, GRANT, models=[Crate])
    (tool,) = [t for t in full.box.tools() if t.name == "change"]
    assert tool.schema["properties"]["step"]["enum"] == [
        "update",
        "delete",
        "restore",
        "insert",
        "change",
    ]
    assert "'restore'" in tool.description
    no_delete = LocalAssistant(
        shop, "mcp_crates:view,query,add,change", models=[Crate]
    )
    (limited,) = [t for t in no_delete.box.tools() if t.name == "change"]
    assert limited.schema["properties"]["step"]["enum"] == [
        "update",
        "insert",
        "change",
    ]


async def test_delete_then_restore_through_the_tool(
    shop: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shop, GRANT, models=[Crate])
    base = {"collection": "mcp_crates", "filter": {"label": "one"}}
    gone = await box.call("change", {"way": "query", "step": "delete", **base})
    assert gone["ok"] is True
    assert gone["affected"] == 1
    plan = await box.call(
        "change", {"way": "query", "step": "restore", **base, "dry_run": True}
    )
    assert (plan["ok"], plan["matched"], plan["affected"]) == (True, 1, 0)
    back = await box.call(
        "change",
        {"way": "query", "step": "restore", **base, "expected_count": 1},
    )
    assert back["ok"] is True
    assert back["affected"] == 1
    row = await shop["mcp_crates"].find_one({"label": "one"})
    assert row is not None
    assert row["_deleted_at"] is None


async def test_a_collection_without_a_model_is_refused_by_the_tool(
    shop: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(
        shop, GRANT, "mcp_bare:view,query,add,change,delete", models=[Crate]
    )
    for request in (
        {"way": "object", "step": "insert", "documents": [{"label": "b"}]},
        {
            "way": "query",
            "step": "update",
            "filter": {"label": "a"},
            "update": {"$set": {"x": 1}},
        },
        {"way": "query", "step": "delete", "filter": {"label": "a"}},
    ):
        answer = await box.call(
            "change", {"collection": "mcp_bare", **request}
        )
        assert_refused(answer, "no model")
        assert "beanie generate" in answer["hint"]
    assert await shop["mcp_bare"].count_documents({}) == 1


async def test_a_document_the_model_refuses_is_shown_with_its_field(
    shop: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shop, GRANT, models=[Crate])
    answer = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "mcp_crates",
            "documents": [{"label": "x", "weight": "heavy-secret-value"}],
        },
    )
    assert_refused(answer, "weight")
    assert "heavy-secret-value" not in answer["error"] + answer["hint"]
    assert "internal" not in answer["error"]
    assert await shop["mcp_crates"].count_documents({}) == 1
