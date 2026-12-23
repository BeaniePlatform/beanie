"""Unit tests for strict MCP tool argument validation against each tool schema."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.unit


class Order(Document):
    plan: str = ""
    seq: int = 0

    class Settings:
        name = "orders"


DELETE_ARGS: dict[str, Any] = {
    "way": "query",
    "step": "delete",
    "collection": "orders",
    "filter": {"plan": "free"},
    "many": True,
}


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_args") as database:
        await init_on(database, Order)
        await database["orders"].insert_many(
            [{"plan": "pro" if i % 2 else "free", "seq": i} for i in range(6)]
        )
        yield database


def make_toolbox(
    database: AsyncDatabase[Any], mode: Mode = Mode.READ_ONLY
) -> Toolbox:
    return Toolbox(
        DataService(database, Policy(mode=mode), models={"orders": Order})
    )


async def order_count(database: AsyncDatabase[Any]) -> int:
    return await database["orders"].count_documents({})


@pytest.mark.parametrize("name", ["dry_run", "hard", "many"])
@pytest.mark.parametrize("value", ["false", "true", "no", 0, 1, 1.0, []])
async def test_a_flag_that_is_not_true_or_false_is_refused(
    shop: AsyncDatabase[Any], name: str, value: Any
) -> None:
    box = make_toolbox(shop, Mode.FULL)
    before = await order_count(shop)
    answer = await box.call("change", {**DELETE_ARGS, name: value})
    assert answer["ok"] is False
    assert name in answer["error"]
    assert "true or false" in answer["error"]
    assert answer["hint"]
    assert await order_count(shop) == before


async def test_a_name_the_tool_does_not_know_is_refused_not_dropped(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop, Mode.FULL)
    before = await order_count(shop)
    answer = await box.call("change", {**DELETE_ARGS, "dryRun": True})
    assert answer["ok"] is False
    assert "dryRun" in answer["error"]
    assert "did you mean 'dry_run'" in answer["error"]
    assert await order_count(shop) == before


async def test_the_real_flags_still_work(shop: AsyncDatabase[Any]) -> None:
    box = make_toolbox(shop, Mode.FULL)
    before = await order_count(shop)
    answer = await box.call("change", {**DELETE_ARGS, "dry_run": True})
    assert answer["ok"] is True
    assert await order_count(shop) == before


async def test_a_wrong_type_is_refused_in_one_wording_per_kind(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop, Mode.FULL)
    text = await box.call("query", {"collection": 5, "pipeline": []})
    ten = await box.call(
        "query", {"collection": "orders", "pipeline": [], "limit": "ten"}
    )
    true = await box.call(
        "query", {"collection": "orders", "pipeline": [], "limit": True}
    )
    flag = await box.call("change", {**DELETE_ARGS, "dry_run": "false"})
    assert text == {
        "ok": False,
        "error": "'collection' must be text",
        "hint": "Pass 'collection' as text, not as another type.",
    }
    for number in (ten, true):
        assert number == {
            "ok": False,
            "error": "'limit' must be a whole number",
            "hint": "Pass 'limit' as a whole number, not as another type.",
        }
    assert flag == {
        "ok": False,
        "error": "'dry_run' must be true or false",
        "hint": "Pass 'dry_run' as true or false, not as another type "
        "(a flag is `true` or `false` without quotes).",
    }


async def test_every_tool_refuses_a_name_it_does_not_know(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop, Mode.FULL)
    for tool in box.tools():
        answer = await box.call(tool.name, {"zzz_unknown": 1})
        assert answer["ok"] is False, tool.name
        assert "zzz_unknown" in answer["error"], tool.name


@pytest.mark.parametrize("name", ["hard", "expected_count"])
async def test_null_means_the_argument_was_not_given(
    shop: AsyncDatabase[Any], name: str
) -> None:
    box = make_toolbox(shop, Mode.FULL)
    before = await order_count(shop)
    answer = await box.call(
        "change", {**DELETE_ARGS, name: None, "dry_run": True}
    )
    assert answer["ok"] is True
    assert await order_count(shop) == before


async def test_null_limit_reads_as_no_limit(shop: AsyncDatabase[Any]) -> None:
    box = make_toolbox(shop)
    answer = await box.call(
        "query", {"collection": "orders", "pipeline": [], "limit": None}
    )
    assert answer["ok"] is True
    assert len(answer["documents"]) == 6


async def test_a_float_is_not_a_whole_number(shop: AsyncDatabase[Any]) -> None:
    box = make_toolbox(shop)
    answer = await box.call(
        "query", {"collection": "orders", "pipeline": [], "limit": 5.0}
    )
    assert answer["ok"] is False
    assert "whole number" in answer["error"]


@pytest.mark.parametrize("tool", ["query", "saved"])
async def test_null_show_and_limit_read_as_not_given(
    shop: AsyncDatabase[Any], tool: str
) -> None:
    box = make_toolbox(shop)
    arguments: dict[str, Any] = {
        "collection": "orders",
        "pipeline": [],
        "limit": None,
        "show": None,
    }
    if tool == "saved":
        arguments = {**arguments, "action": "save", "name": "all"}
    answer = await box.call(tool, arguments)
    assert answer["ok"] is True, answer


async def test_a_null_topic_reads_as_the_default_topic(
    shop: AsyncDatabase[Any],
) -> None:
    box = make_toolbox(shop)
    plain = await box.call("describe", {})
    nulled = await box.call("describe", {"topic": None})
    assert nulled["ok"] is True, nulled
    assert nulled == plain
