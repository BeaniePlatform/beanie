"""DataService writes to modeled collections go through the row gateway.

A write by filter and operators updates the revision and resets the model
cache without running model hooks or validation.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.actions import Update, before_event
from beanie.exceptions import PolicyError, RevisionConflictError
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

HOOK_CALLS: list[str] = []


class RevisedOrder(Document):
    code: str = ""
    quantity: int = 0

    class Settings:
        name = "revised_orders"
        use_revision = True
        use_cache = True
        use_soft_delete = True

    @before_event(Update)
    def note_update(self) -> None:
        HOOK_CALLS.append("update")


class PlainOrder(Document):
    code: str = ""

    class Settings:
        name = "plain_orders"


@pytest.fixture
async def gateway_env() -> AsyncIterator[
    tuple[AsyncDatabase[Any], DataService]
]:
    HOOK_CALLS.clear()
    async with scratch_database("acc_gateway") as db:
        await init_on(db, RevisedOrder, PlainOrder)
        service = DataService(
            db,
            Policy(mode=Mode.FULL, allow_hard_delete=True),
            models={
                "revised_orders": RevisedOrder,
                "plain_orders": PlainOrder,
            },
        )
        yield db, service


async def _revision(db: AsyncDatabase[Any], name: str, doc_id: Any) -> Any:
    row = await db[name].find_one({"_id": doc_id})
    assert row is not None
    return row.get("_revision_id")


async def test_update_changes_revision_and_runs_no_hook(
    gateway_env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = gateway_env
    doc = await RevisedOrder(code="a").insert()
    before = await _revision(db, "revised_orders", doc.id)
    assert before is not None
    await service.update(
        "revised_orders", {"code": "a"}, {"$set": {"quantity": 5}}
    )
    assert await _revision(db, "revised_orders", doc.id) != before
    assert HOOK_CALLS == []


async def test_stale_copy_cannot_save_over_service_write(
    gateway_env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = gateway_env
    stale = await RevisedOrder(code="a").insert()
    await service.update(
        "revised_orders", {"code": "a"}, {"$set": {"quantity": 5}}
    )
    stale.quantity = 1
    with pytest.raises(RevisionConflictError, match="revision_id") as caught:
        await stale.save()
    assert caught.value.beanie_hint


async def test_soft_delete_changes_revision(
    gateway_env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = gateway_env
    doc = await RevisedOrder(code="a").insert()
    first = await _revision(db, "revised_orders", doc.id)
    await service.delete("revised_orders", {"code": "a"})
    row = await db["revised_orders"].find_one({"_id": doc.id})
    assert row is not None
    assert row["_deleted_at"] is not None
    assert row["_revision_id"] != first


async def test_write_resets_model_cache(
    gateway_env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = gateway_env
    await RevisedOrder(code="a").insert()
    cached = await RevisedOrder.find_one({"code": "a"})
    assert cached is not None
    assert cached.quantity == 0
    await service.update(
        "revised_orders", {"code": "a"}, {"$set": {"quantity": 7}}
    )
    refreshed = await RevisedOrder.find_one({"code": "a"})
    assert refreshed is not None
    assert refreshed.quantity == 7
    await service.delete("revised_orders", {"code": "a"}, hard=True)
    assert await RevisedOrder.find_one({"code": "a"}) is None


async def test_insert_stores_revision(
    gateway_env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = gateway_env
    result = await service.insert("revised_orders", [{"code": "z"}])
    assert await _revision(db, "revised_orders", result.ids[0]) is not None


async def test_hand_written_revision_is_refused(
    gateway_env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = gateway_env
    await RevisedOrder(code="a").insert()
    with pytest.raises(PolicyError, match="_revision_id") as caught:
        await service.update(
            "revised_orders", {"code": "a"}, {"$set": {"_revision_id": "x"}}
        )
    assert caught.value.beanie_hint


async def test_collection_without_use_revision_is_not_revised(
    gateway_env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = gateway_env
    doc = await PlainOrder(code="a").insert()
    await service.update(
        "plain_orders", {"code": "a"}, {"$set": {"code": "b"}}
    )
    row = await db["plain_orders"].find_one({"_id": doc.id})
    assert row is not None
    assert "_revision_id" not in row


async def test_update_many_gives_rows_one_new_revision(
    gateway_env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = gateway_env
    await RevisedOrder(code="m", quantity=1).insert()
    await RevisedOrder(code="m", quantity=2).insert()
    before = {
        row["_revision_id"]
        async for row in db["revised_orders"].find({"code": "m"})
    }
    assert len(before) == 2
    await service.update(
        "revised_orders", {"code": "m"}, {"$set": {"quantity": 9}}, many=True
    )
    after = {
        row["_revision_id"]
        async for row in db["revised_orders"].find({"code": "m"})
    }
    assert len(after) == 1
    assert not after & before


async def test_insert_into_model_without_revision_stores_none(
    gateway_env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = gateway_env
    result = await service.insert("plain_orders", [{"code": "z"}])
    row = await db["plain_orders"].find_one({"_id": result.ids[0]})
    assert row is not None
    assert "_revision_id" not in row
