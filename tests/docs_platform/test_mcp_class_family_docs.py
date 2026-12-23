"""The example insert of a class family in docs/batteries/mcp.md, run for real
through the models a server was started with (the root and its children)."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

PAGE = (REPOSITORY / "docs" / "batteries" / "mcp-tools.md").read_text("utf-8")


class Animal(Document):
    name: str = ""

    class Settings:
        name = "animals"
        is_root = True


class Dog(Animal):
    barks: bool = False


class Cat(Animal):
    lives: int = 9


@pytest.fixture
async def zoo() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("docs_mcp_family") as db:
        await init_on(db, Animal, Dog, Cat)
        yield db


async def test_the_documented_insert_writes_the_child(
    zoo: AsyncDatabase[Any],
) -> None:
    block = re.search(r"```json insert-child\n(.*?)\n```", PAGE, re.S)
    assert block is not None
    box = LocalAssistant(
        zoo, "animals:view,query,add", models=[Animal, Dog, Cat]
    )
    answer = await box.call("change", json.loads(block.group(1)))
    assert answer["ok"] is True, answer
    row = await zoo["animals"].find_one({"name": "rex"})
    assert row is not None
    assert row["_class_id"] == "Animal.Dog"
    assert row["barks"] is True
