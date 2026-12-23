"""MCP `change` enforces the guard filter at the write on default models.

Conflicting concurrent guarded changes cannot both succeed; an unrelated
concurrent field edit is preserved (both single-document and many=True); and a
row deleted between load and write is refused and never resurrected.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import Save, before_event
from beanie.platform.access._collection_rules import CollectionRules
from tests.support.database import init_on, scratch_database
from tests.support.mcp import LocalAssistant, assert_refused

pytestmark = pytest.mark.feature

ON_SAVE: list[Callable[[Document], Awaitable[None]]] = []


class InventoryItem(Document):
    """Default Document: no state management, no revision tracking."""

    sku: str
    price: int = 0
    stock: int = 0
    category: str = "general"

    class Settings:
        name = "mgc_items"

    @before_event(Save)
    async def on_save(self) -> None:
        if ON_SAVE:
            await ON_SAVE[0](self)


RULES = {"mgc_items": CollectionRules(run_hooks=True)}
GRANT = "mgc_items:view,query,change,delete"


@pytest.fixture
async def warehouse() -> AsyncIterator[AsyncDatabase[Any]]:
    ON_SAVE.clear()
    async with scratch_database("mcp_guarded") as db:
        await init_on(db, InventoryItem)
        try:
            yield db
        finally:
            ON_SAVE.clear()


def _change(
    doc_id: Any,
    old_price: int,
    new_price: int,
    *,
    expected_count: int | None = 1,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "collection": "mgc_items",
        "way": "object",
        "step": "change",
        "filter": {"_id": str(doc_id), "price": old_price},
        "set": {"price": new_price},
    }
    if expected_count is not None:
        payload["expected_count"] = expected_count
    return payload


@pytest.mark.parametrize("expected_count", [None, 1])
async def test_two_concurrent_mcp_guarded_changes_to_same_field_do_not_both_succeed(
    warehouse: AsyncDatabase[Any],
    expected_count: int | None,
) -> None:
    doc = await InventoryItem(sku="W1", price=10, stock=5).insert()
    box = LocalAssistant(
        warehouse, GRANT, models=[InventoryItem], collections=RULES
    )
    barrier = asyncio.Barrier(2)

    async def wait_both(_item: Document) -> None:
        await barrier.wait()

    ON_SAVE.append(wait_both)
    first, second = await asyncio.gather(
        box.call(
            "change",
            _change(doc.id, 10, 20, expected_count=expected_count),
        ),
        box.call(
            "change",
            _change(doc.id, 10, 30, expected_count=expected_count),
        ),
    )
    winners = [a for a in (first, second) if a["ok"]]
    losers = [a for a in (first, second) if not a["ok"]]
    assert len(winners) == 1, (first, second)
    assert len(losers) == 1, (first, second)
    assert winners[0]["matched"] == 1
    assert winners[0]["affected"] == 1
    assert_refused(losers[0], "after it was read")
    assert "Read the document" in losers[0]["hint"]
    row = await warehouse["mgc_items"].find_one({"_id": doc.id})
    assert row is not None
    expected_price = 20 if first["ok"] else 30
    assert row["price"] == expected_price


@pytest.mark.parametrize("expected_count", [None, 1])
async def test_mcp_guarded_change_does_not_clobber_concurrent_edit_to_other_field(
    warehouse: AsyncDatabase[Any],
    expected_count: int | None,
) -> None:
    doc = await InventoryItem(sku="W2", price=10, stock=5).insert()
    box = LocalAssistant(
        warehouse, GRANT, models=[InventoryItem], collections=RULES
    )

    async def edit_stock(item: Document) -> None:
        await warehouse["mgc_items"].update_one(
            {"_id": item.id}, {"$set": {"stock": 99}}
        )

    ON_SAVE.append(edit_stock)
    answer = await box.call(
        "change", _change(doc.id, 10, 20, expected_count=expected_count)
    )
    assert answer["ok"] is True, answer
    assert answer["matched"] == 1
    assert answer["affected"] == 1
    row = await warehouse["mgc_items"].find_one({"_id": doc.id})
    assert row is not None
    assert row["price"] == 20
    assert row["stock"] == 99


@pytest.mark.parametrize("expected_count", [None, 1])
async def test_mcp_guarded_change_does_not_resurrect_concurrently_deleted_row(
    warehouse: AsyncDatabase[Any],
    expected_count: int | None,
) -> None:
    doc = await InventoryItem(sku="W3", price=10, stock=5).insert()
    box = LocalAssistant(
        warehouse, GRANT, models=[InventoryItem], collections=RULES
    )

    async def delete_row(item: Document) -> None:
        await warehouse["mgc_items"].delete_one({"_id": item.id})

    ON_SAVE.append(delete_row)
    answer = await box.call(
        "change", _change(doc.id, 10, 20, expected_count=expected_count)
    )
    assert_refused(answer, "after it was read")
    assert "Read the document" in answer["hint"]
    assert await warehouse["mgc_items"].find_one({"_id": doc.id}) is None


async def test_mcp_guarded_many_change_does_not_clobber_concurrent_edit_to_other_field(
    warehouse: AsyncDatabase[Any],
) -> None:
    first = await InventoryItem(
        sku="WM1", price=10, stock=5, category="books"
    ).insert()
    second = await InventoryItem(
        sku="WM2", price=10, stock=5, category="books"
    ).insert()
    box = LocalAssistant(
        warehouse, GRANT, models=[InventoryItem], collections=RULES
    )

    async def edit_second_stock(item: Document) -> None:
        if item.id == second.id:
            await warehouse["mgc_items"].update_one(
                {"_id": second.id}, {"$set": {"stock": 99}}
            )

    ON_SAVE.append(edit_second_stock)
    answer = await box.call(
        "change",
        {
            "collection": "mgc_items",
            "way": "object",
            "step": "change",
            "filter": {"category": "books", "price": 10},
            "set": {"price": 20},
            "many": True,
        },
    )
    assert answer["ok"] is True, answer
    assert answer["matched"] == 2
    assert answer["affected"] == 2
    row_first = await warehouse["mgc_items"].find_one({"_id": first.id})
    row_second = await warehouse["mgc_items"].find_one({"_id": second.id})
    assert row_first is not None
    assert row_second is not None
    assert (row_first["price"], row_first["stock"]) == (20, 5)
    assert (row_second["price"], row_second["stock"]) == (20, 99)
