"""Feature tests: what the toolbox hands out cannot be changed by its client, and hints match the mode."""

import copy
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp import _toolbox as toolbox
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Order(Document):
    number: int

    class Settings:
        name = "orders"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_toolbox_copies") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_many([{"number": i} for i in range(3)])
        yield db


def _box(db: AsyncDatabase[Any], mode: Mode) -> Toolbox:
    return Toolbox(
        DataService(db, Policy(mode=mode), models={"orders": Order})
    )


@contextmanager
def _shared_tables_restored() -> Iterator[None]:
    """The tables of the module are put back in place when a test that fails
    on a shared table has changed them, so no other test of the worker sees
    the damage."""
    names = ("EXAMPLES", "QUERY_PROPERTIES", "CODE_HELP")
    saved = {
        name: (live, copy.deepcopy(live))
        for name in names
        if isinstance(live := getattr(toolbox, name, None), list | dict)
    }
    try:
        yield
    finally:
        for live, before in saved.values():
            if isinstance(live, list):
                live[:] = before
            else:
                live.clear()
                live.update(before)


async def test_a_changed_help_answer_does_not_change_the_next_one(
    shop: AsyncDatabase[Any],
) -> None:
    box = _box(shop, Mode.READ_ONLY)
    with _shared_tables_restored():
        first = await box.call("describe", {"topic": "query"})
        before = copy.deepcopy(first)
        first["examples"][0]["question"] = "tampered"
        first["examples"][0]["query"]["pipeline"].append({"$limit": 1})
        first["examples"].append({"question": "extra"})
        first["code"]["what"] = "tampered"
        first["gate"].append("tampered")
        first["limits"]["max_limit"] = 1
        second = await box.call("describe", {"topic": "query"})
        assert second == before


async def test_a_changed_tool_schema_does_not_change_the_next_listing(
    shop: AsyncDatabase[Any],
) -> None:
    box = _box(shop, Mode.READ_ONLY)
    with _shared_tables_restored():
        first = {tool.name: tool for tool in box.tools()}
        first["query"].schema["properties"]["limit"]["minimum"] = 500
        first["saved"].schema["properties"]["limit"]["minimum"] = 500
        assert (await box.call("describe", {}))["ok"] is True
        again = {tool.name: tool for tool in box.tools()}
        assert again["query"].schema["properties"]["limit"]["minimum"] == 1
        assert again["saved"].schema["properties"]["limit"]["minimum"] == 1


async def test_the_hint_lists_only_the_steps_of_the_mode(
    shop: AsyncDatabase[Any],
) -> None:
    box = _box(shop, Mode.NO_DELETE)
    answer = await box.call(
        "change", {"way": "query", "step": "remove", "collection": "orders"}
    )
    assert answer == {
        "ok": False,
        "error": "unknown step 'remove' for the way 'query'",
        "hint": "Steps of the way 'query': update",
    }
