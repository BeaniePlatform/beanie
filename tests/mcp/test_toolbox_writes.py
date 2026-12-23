"""Feature tests for MCP change tool: writes, dry runs, costs, guards, MQL write types, and max_affected config."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.executors.cli import cli
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp import McpConfig
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    server_dsn,
)

pytestmark = pytest.mark.feature


class Metric(Document):
    quantity: int


class Order(Document):
    customer: str = ""
    plan: str = ""
    amount: int = 0

    class Settings:
        name = "orders"


class Note(Document):
    text: str = ""

    class Settings:
        name = "notes"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_writes") as database:
        await init_on(database, Order, Note)
        await database["orders"].insert_many(
            [
                {
                    "customer": f"customer_{i}",
                    "plan": "pro" if i % 2 else "free",
                    "amount": 10 * (i + 1),
                }
                for i in range(6)
            ]
        )
        await database["orders"].create_index("plan")
        await database["notes"].insert_many(
            [{"text": "first"}, {"text": "second"}]
        )
        yield database


def make_toolbox(
    database: AsyncDatabase[Any],
    mode: Mode = Mode.FULL,
    **options: Any,
) -> Toolbox:
    service = DataService(
        database,
        Policy(mode=mode, **options),
        audit=MemoryAudit(),
        models={"orders": Order, "notes": Note},
    )
    return Toolbox(service)


def _invoke_mcp_cli(*args: str) -> Result:
    return CliRunner().invoke(cli, ["mcp", *args])


# ------------------------------------------------------------ change writes


async def test_an_insert_dry_run_writes_nothing(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop, Mode.FULL)
    before = await shop["notes"].count_documents({})
    tried = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "notes",
            "documents": [{"text": "third"}],
            "dry_run": True,
        },
    )
    assert tried["ok"] is True
    assert tried["dry_run"] is True
    assert tried["affected"] == 0
    assert await shop["notes"].count_documents({}) == before


async def test_a_change_reports_its_cost_and_warnings(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop, Mode.FULL, scan_warn_docs=1)
    indexed = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"plan": "pro"},
            "update": {"$set": {"plan": "pro"}},
            "many": True,
            "dry_run": True,
        },
    )
    assert indexed["cost"]["scan"] == "index"
    assert indexed["warnings"] == []
    scanned = await box.call(
        "change",
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"amount": 10},
            "dry_run": True,
        },
    )
    assert scanned["cost"]["scan"] == "collection"
    assert "plan_1" in scanned["warnings"][0]
    assert await shop["orders"].count_documents({}) == 6


async def test_a_change_without_a_plan_has_no_cost(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop, Mode.FULL)
    inserted = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "notes",
            "documents": [{"text": "third"}],
        },
    )
    assert inserted["cost"] is None
    assert inserted["warnings"] == []


async def test_a_full_scan_write_can_be_refused_by_the_policy(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop, Mode.FULL, scan_warn_docs=1, max_scan_docs=3)
    refused = await box.call(
        "change",
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"amount": 10},
        },
    )
    assert refused["ok"] is False
    assert "reads all 6" in refused["error"]
    assert "plan_1" in refused["hint"]
    assert await shop["orders"].count_documents({}) == 6


async def test_insert_update_delete(shop: AsyncDatabase[Any]) -> None:
    box = make_toolbox(shop, Mode.FULL)
    inserted = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "notes",
            "documents": [{"text": "third"}],
        },
    )
    assert inserted["ok"] is True
    assert inserted["affected"] == 1
    assert len(inserted["ids"]) == 1
    updated = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "notes",
            "filter": {"text": "third"},
            "update": {"$set": {"text": "fourth"}},
        },
    )
    assert (updated["matched"], updated["affected"]) == (1, 1)
    deleted = await box.call(
        "change",
        {
            "way": "query",
            "step": "delete",
            "collection": "notes",
            "filter": {"text": "fourth"},
        },
    )
    assert deleted["affected"] == 1
    assert await shop["notes"].count_documents({}) == 2


async def test_change_guards_come_back_as_answers(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop, Mode.NO_DELETE)
    result = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"plan": "pro"},
            "update": {"$set": {"flagged": True}},
        },
    )
    assert result["ok"] is False
    assert "matches 3" in result["error"]
    result = await box.call(
        "change",
        {
            "way": "query",
            "step": "delete",
            "collection": "orders",
            "filter": {"plan": "pro"},
        },
    )
    # a mode without Delete does not offer the step at all
    assert result["ok"] is False
    assert "unknown step 'delete'" in result["error"]
    assert result["hint"] == "Steps of the way 'query': update"
    assert await shop["orders"].count_documents({"flagged": True}) == 0
    assert await shop["orders"].count_documents({}) == 6


async def test_change_dry_run_and_expected_count(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop, Mode.NO_DELETE)
    dry = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"plan": "pro"},
            "update": {"$set": {"flagged": True}},
            "many": True,
            "dry_run": True,
        },
    )
    assert (dry["matched"], dry["affected"], dry["dry_run"]) == (3, 0, True)
    done = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": {"plan": "pro"},
            "update": {"$set": {"flagged": True}},
            "many": True,
            "expected_count": 3,
        },
    )
    assert done["affected"] == 3


async def test_unknown_change_steps(shop: AsyncDatabase[Any]) -> None:
    result = await make_toolbox(shop, Mode.FULL).call(
        "change", {"way": "query", "step": "truncate", "collection": "orders"}
    )
    assert result["ok"] is False
    assert "update, delete, restore" in result["hint"]


def test_the_change_tool_describes_its_filter_as_plain_mongodb(
    shop: AsyncDatabase[Any],
) -> None:
    tools = {t.name: t for t in make_toolbox(shop, Mode.FULL).tools()}
    assert "MongoDB filter" in tools["change"].description
    assert "MongoDB filter" in json.dumps(tools["change"].schema)


# --------------------------------------------------------- change validation


@pytest.mark.parametrize("documents", [[1], ["text"], [{"a": 1}, None], [[]]])
async def test_every_document_to_insert_is_an_object(
    shop: AsyncDatabase[Any], documents: list[Any]
) -> None:
    answer = await make_toolbox(shop, Mode.NO_DELETE).call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": documents,
        },
    )
    assert answer["ok"] is False
    assert "every document" in answer["error"]
    assert "internal error" not in answer["error"]


@pytest.mark.parametrize("documents", ["text", {"a": 1}, None])
async def test_insert_needs_a_list_of_documents(
    shop: AsyncDatabase[Any], documents: Any
) -> None:
    answer = await make_toolbox(shop, Mode.NO_DELETE).call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "orders",
            "documents": documents,
        },
    )
    assert answer["ok"] is False
    assert "'documents' as a list" in answer["error"]


async def test_a_text_argument_must_be_text(
    shop: AsyncDatabase[Any],
) -> None:
    answer = await make_toolbox(shop, Mode.NO_DELETE).call(
        "change", {"way": "query", "step": "update", "collection": 5}
    )
    assert answer == {
        "ok": False,
        "error": "'collection' must be text",
        "hint": "Pass 'collection' as text, not as another type.",
    }


async def test_an_object_argument_must_be_an_object(
    shop: AsyncDatabase[Any],
) -> None:
    answer = await make_toolbox(shop, Mode.NO_DELETE).call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": "orders",
            "filter": "plan",
            "update": {"$set": {"amount": 1}},
        },
    )
    assert answer["ok"] is False
    assert "as an object" in answer["error"]


# ----------------------------------------------------------- MQL write types


async def test_a_write_by_mql_stores_a_wrong_type_as_it_is() -> None:
    async with init(
        Metric, skip_indexes=True, skip_search_indexes=True
    ) as handle:
        await Metric(quantity=1).insert()
        collection_name = Metric.beanie_model.collection_name
        assert collection_name is not None
        service = DataService(
            handle.database,
            Policy(mode=Mode.FULL),
            models={collection_name: Metric},
        )
        box = Toolbox(service, models={collection_name: Metric})
        answer = await box.call(
            "change",
            {
                "way": "query",
                "step": "update",
                "collection": collection_name,
                "filter": {"quantity": 1},
                "update": {"$set": {"quantity": "abc"}},
                "expected_count": 1,
            },
        )
        assert answer["ok"] is True, answer
        stored = await handle.database[collection_name].find_one()
        assert stored is not None
        assert stored["quantity"] == "abc"


# ----------------------------------------------- max_affected in python and the top level of the file


def test_max_affected_is_configurable_in_python() -> None:
    pytest.importorskip("mcp")
    assert McpConfig(max_affected=5).max_affected == 5


@pytest.mark.parametrize("section", [""])
def test_the_toml_file_refuses_max_affected(
    tmp_path: Path, section: str
) -> None:
    pytest.importorskip("mcp")
    path = tmp_path / "beanie.toml"
    path.write_text(f"{section}max_affected = 5\n", encoding="utf-8")
    result = _invoke_mcp_cli(
        "--connection-string",
        server_dsn(),
        "--config",
        str(path),
    )
    assert result.exit_code != 0
    assert "max_affected" in result.output
