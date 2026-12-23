"""Feature tests for the Sensitive[T] fields of a model in the MCP tools."""

from typing import Any

import pytest
from bson import DBRef
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.fields import Sensitive
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

pytest.importorskip("mcp")


class CardPart(BaseModel):
    pan: Sensitive[str]
    brand: str


class Guest(Document):
    name: str
    mail: Sensitive[str]
    cards: list[CardPart] = []

    class Settings:
        name = "sensitive_guests"


async def _seed_orders(database: AsyncDatabase[Any]) -> None:
    await database["customers"].insert_many(
        [{"_id": 1, "name": "ann"}, {"_id": 2, "name": "bob"}]
    )
    await database["orders"].insert_many(
        [{"total": 5, "customer": DBRef("customers", 1)}]
    )


# -------------------------------------------------------- Sensitive[T] fields


async def test_the_query_tool_does_not_mask_the_fields_of_the_type() -> None:
    async with scratch_database("mcp_sensitive_q") as database:
        await init_on(database, Guest, skip_indexes=True)
        await database["sensitive_guests"].insert_one(
            {
                "name": "ann",
                "mail": "ann@x.io",
                "cards": [{"pan": "4111", "brand": "visa"}],
            }
        )
        service = DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            models={"sensitive_guests": Guest},
            audit=MemoryAudit(),
        )
        box = Toolbox(service)
        result = await box.call("query", {"collection": "sensitive_guests"})
        [row] = result["documents"]
        assert row["mail"] == "ann@x.io"
        assert row["cards"] == [{"pan": "4111", "brand": "visa"}]
        assert "hidden_fields" not in result


async def test_describe_names_the_fields_of_the_type_as_sensitive() -> None:
    async with scratch_database("mcp_sensitive_d") as database:
        await init_on(database, Guest, skip_indexes=True)
        await database["sensitive_guests"].insert_one(
            {
                "name": "ann",
                "mail": "ann@x.io",
                "cards": [{"pan": "4111", "brand": "visa"}],
            }
        )
        service = DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            models={"sensitive_guests": Guest},
            audit=MemoryAudit(),
        )
        box = Toolbox(service)
        result = await box.call(
            "describe",
            {"topic": "collection", "collection": "sensitive_guests"},
        )
        fields = {f["path"]: f for f in result["fields"]}
        assert fields["mail"]["types"] == ["string"]
        assert fields["mail"]["sensitive"] is True
        assert fields["cards.pan"]["types"] == ["string"]
        assert fields["cards.pan"]["sensitive"] is True
        assert "sensitive" not in fields["name"]
        assert fields["cards.brand"].get("sensitive") is None
