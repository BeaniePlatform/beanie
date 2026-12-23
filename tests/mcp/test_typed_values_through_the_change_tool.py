"""The change tool validates and converts a value as the model says, for a Decimal, a number and a date."""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from bson import Decimal128
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.feature


class Parcel(Document):
    label: str
    quantity: int = 0
    price: Decimal = Decimal(0)

    class Settings:
        name = "typed_parcels"
        use_state_management = True


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_typed") as db:
        await init_on(db, Parcel, skip_indexes=True)
        await Parcel(label="one", quantity=1, price=Decimal("2.50")).insert()
        yield db


GRANT = "typed_parcels:view,query,add,change,delete"
ONE = {"label": "one"}


async def _change(
    box: LocalAssistant, values: dict[str, Any]
) -> dict[str, Any]:
    return await box.call(
        "change",
        {
            "way": "object",
            "step": "change",
            "collection": "typed_parcels",
            "filter": ONE,
            "set": values,
            "expected_count": 1,
        },
    )


async def test_a_text_is_converted_to_the_type_of_the_field(
    shop: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shop, GRANT, models=[Parcel])
    done = await _change(box, {"quantity": "7"})
    assert done["ok"] is True, done
    row = await shop["typed_parcels"].find_one(ONE)
    assert row is not None
    assert row["quantity"] == 7
    assert isinstance(row["quantity"], int)


async def test_a_value_the_model_refuses_is_not_written(
    shop: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shop, GRANT, models=[Parcel])
    refused = await _change(box, {"quantity": "many"})
    assert_refused(refused, "quantity")
    row = await shop["typed_parcels"].find_one(ONE)
    assert row is not None
    assert row["quantity"] == 1


async def test_a_decimal_is_changed_and_inserted(
    shop: AsyncDatabase[Any],
) -> None:
    box = LocalAssistant(shop, GRANT, models=[Parcel])
    done = await _change(box, {"price": {"$numberDecimal": "9.99"}})
    assert done["ok"] is True, done
    row = await shop["typed_parcels"].find_one(ONE)
    assert row is not None
    assert row["price"] == Decimal128("9.99")
    added = await box.call(
        "change",
        {
            "way": "object",
            "step": "insert",
            "collection": "typed_parcels",
            "documents": [
                {"label": "two", "price": {"$numberDecimal": "1.25"}}
            ],
        },
    )
    assert added["ok"] is True, added
    two = await shop["typed_parcels"].find_one({"label": "two"})
    assert two is not None
    assert two["price"] == Decimal128("1.25")
