"""Admin inline edits enforce the guard filter at the write on default models.

Conflicting concurrent edits produce one saved and one conflict; concurrent
edits to different fields both succeed without clobbering each other; an
unrelated concurrent edit to another field is preserved; and a row deleted
between load and write is reported missing and never resurrected.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import Save, before_event
from beanie.platform.admin import ModelAdmin
from tests.support.admin import EMBEDDED_TOKEN, SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = EMBEDDED_TOKEN
ON_SAVE: list[Callable[[Document], Awaitable[None]]] = []


class CatalogItem(Document):
    """Default Document: no state management, no revision tracking."""

    sku: str
    price: int = 0
    stock: int = 0

    class Settings:
        name = "igw_items"

    @before_event(Save)
    async def on_save(self) -> None:
        if ON_SAVE:
            await ON_SAVE[0](self)


class CatalogItemAdmin(ModelAdmin):
    run_hooks = True


@pytest.fixture
async def panel(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> AsyncIterator[tuple[SessionClient, AsyncDatabase[Any]]]:
    ON_SAVE.clear()
    await init_on(scratch_db, CatalogItem)
    client: SessionClient = await make_embedded_client(
        {"allow_hard_delete": True},
        models=[CatalogItem],
        registry={CatalogItem: CatalogItemAdmin},
    )
    try:
        yield client, scratch_db
    finally:
        ON_SAVE.clear()


async def _inline_save(
    client: SessionClient, doc_id: Any, field: str, old: str, new: str
) -> dict[str, Any]:
    reply = await client.post(
        "/c/igw_items/inline",
        json={
            "documents": [
                {
                    "id": str(doc_id),
                    "fields": [{"name": field, "old": old, "new": new}],
                }
            ]
        },
        headers=TOKEN,
    )
    assert reply.status_code == 200, reply.text
    result: dict[str, Any] = reply.json()["results"][0]
    return result


async def test_two_concurrent_inline_edits_to_same_field_produce_one_saved_and_one_conflict(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await CatalogItem(sku="I1", price=10, stock=5).insert()
    barrier = asyncio.Barrier(2)

    async def wait_both(_item: Document) -> None:
        await barrier.wait()

    ON_SAVE.append(wait_both)
    first, second = await asyncio.gather(
        _inline_save(client, doc.id, "price", "10", "20"),
        _inline_save(client, doc.id, "price", "10", "30"),
    )
    statuses = sorted([first["status"], second["status"]])
    assert statuses == ["conflict", "saved"], (first, second)
    winner, loser = (
        (first, second) if first["status"] == "saved" else (second, first)
    )
    expected_price = 20 if first["status"] == "saved" else 30
    assert winner["values"]["price"]["old"] == str(expected_price)
    assert winner["values"]["price"]["null"] is False
    assert loser["conflicts"] == [
        {"name": "price", "current": str(expected_price), "null": False}
    ]
    row = await db["igw_items"].find_one({"_id": doc.id})
    assert row is not None
    assert row["price"] == expected_price


async def test_two_concurrent_inline_edits_to_different_fields_both_succeed_without_clobber(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await CatalogItem(sku="I4", price=10, stock=5).insert()
    barrier = asyncio.Barrier(2)

    async def wait_both(_item: Document) -> None:
        await barrier.wait()

    ON_SAVE.append(wait_both)
    price_reply, stock_reply = await asyncio.gather(
        _inline_save(client, doc.id, "price", "10", "20"),
        _inline_save(client, doc.id, "stock", "5", "99"),
    )
    assert price_reply["status"] == "saved", price_reply
    assert stock_reply["status"] == "saved", stock_reply
    assert price_reply["values"]["price"]["old"] == "20"
    assert stock_reply["values"]["stock"]["old"] == "99"
    row = await db["igw_items"].find_one({"_id": doc.id})
    assert row is not None
    assert row["price"] == 20
    assert row["stock"] == 99


async def test_inline_edit_does_not_clobber_concurrent_edit_to_another_field(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await CatalogItem(sku="I2", price=10, stock=5).insert()

    async def edit_stock(item: Document) -> None:
        await db["igw_items"].update_one(
            {"_id": item.id}, {"$set": {"stock": 99}}
        )

    ON_SAVE.append(edit_stock)
    result = await _inline_save(client, doc.id, "price", "10", "20")
    assert result["status"] == "saved", result
    assert result["values"]["price"]["old"] == "20"
    row = await db["igw_items"].find_one({"_id": doc.id})
    assert row is not None
    assert row["price"] == 20
    assert row["stock"] == 99


async def test_inline_edit_does_not_resurrect_concurrently_deleted_row(
    panel: tuple[SessionClient, AsyncDatabase[Any]],
) -> None:
    client, db = panel
    doc = await CatalogItem(sku="I3", price=10, stock=5).insert()

    async def delete_row(item: Document) -> None:
        await db["igw_items"].delete_one({"_id": item.id})

    ON_SAVE.append(delete_row)
    result = await _inline_save(client, doc.id, "price", "10", "20")
    assert result["status"] == "missing", result
    assert await db["igw_items"].find_one({"_id": doc.id}) is None
