"""The examples of "How a change is written" in docs/batteries/mcp.md run.

Each JSON line of the section is sent to the `change` tool of a real server
box (its collection names mapped to models of this module) and the answer is
the one the page promises. The TOML example is read by the config reader.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access._collection_rules import (
    CollectionRules,
    read_collection_tables,
)
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

PAGE = (REPOSITORY / "docs" / "batteries" / "mcp-tools.md").read_text("utf-8")
SECTION = PAGE[PAGE.index("## How a change is written") :]
BLOCKS = re.findall(r"```(json|toml)\n(.*?)```", SECTION, flags=re.DOTALL)


class Order(Document):
    status: str = "draft"

    class Settings:
        name = "orders"


class PlainN(Document):
    n: int = 0

    class Settings:
        name = "plain_n"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("docs_mcp_change") as db:
        await init_on(db, Order, PlainN)
        yield db


def _requests() -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for kind, body in BLOCKS
        if kind == "json"
        for line in body.strip().splitlines()
    ]


def test_the_page_has_the_examples_this_test_runs() -> None:
    assert len(_requests()) == 4
    assert [kind for kind, _ in BLOCKS] == ["toml", "json", "json"]


def test_the_toml_example_turns_run_hooks_on() -> None:
    (body,) = [body for kind, body in BLOCKS if kind == "toml"]
    found = read_collection_tables(tomllib.loads(body)["collections"])
    assert found["orders"].run_hooks is True


async def test_every_json_example_runs_as_the_page_says(
    shop: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(
        shop,
        "orders:view,query,add,change,delete",
        "plain_n:view,query,add,change",
        models=[Order, PlainN],
        collections={"orders": CollectionRules(run_hooks=True)},
    )
    await Order.insert_many([Order(status="draft") for _ in range(12)])
    first = await shop["orders"].find_one({})
    assert first is not None
    await shop["plain_n"].insert_one({"n": 1})
    update, change, insert, wrong_type = _requests()
    answers = []
    for request in (update, change, insert, wrong_type):
        if request.get("filter") == {"_id": "..."}:
            request = {**request, "filter": {"_id": str(first["_id"])}}
        answers.append(await box.call("change", request))
    assert [a["ok"] for a in answers] == [True] * 4, answers
    assert answers[0]["way"] == "query"
    assert answers[0]["affected"] == 12
    assert answers[1]["way"] == "object"
    assert answers[2]["way"] == "object"
    stored = await shop["plain_n"].find_one({})
    assert stored is not None
    assert stored["n"] == "abc"
