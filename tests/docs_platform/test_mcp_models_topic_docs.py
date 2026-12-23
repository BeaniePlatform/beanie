"""The example call of the topic `models` in docs/batteries/mcp.md, run for
real against a database with the models it names."""

import json
import re
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.database import init
from tests.support.mcp import LocalAssistant
from tests.support.process import REPOSITORY

PAGE = (REPOSITORY / "docs" / "batteries" / "mcp-tools.md").read_text("utf-8")


class Shop(Document):
    """A shop of the chain."""

    title: str


@pytest.fixture
async def database() -> AsyncIterator[AsyncDatabase[Any]]:
    async with init(Shop) as handle:
        await Shop(title="main").insert()
        yield handle.database


async def test_the_documented_call_is_answered(
    database: AsyncDatabase[Any],
) -> None:
    block = re.search(r"```json describe-models\n(.*?)\n```", PAGE, re.S)
    assert block is not None
    call = json.loads(block.group(1))
    name = Shop.beanie_model.collection_name
    box = LocalAssistant(database, f"{name}:view", models=[Shop]).box
    page = await box.call("describe", call)
    assert page["ok"] is True
    assert page["model"] == "Shop"
    assert page["doc"] == "A shop of the chain."
