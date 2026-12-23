"""Guarded writes by object enforce the caller's filter at the write itself.

When two callers race on a guarded field, at most one succeeds; an unrelated
concurrent field edit is preserved instead of clobbered; a field mutated by a
before-save hook is still persisted; and a document deleted between load and
write is never resurrected.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.actions import Save, SaveChanges, before_event
from beanie.exceptions import RevisionChangedError
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._journal import Journal
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

ON_SAVE: list[Callable[[Document], Awaitable[None]]] = []
ON_SAVE_CHANGES: list[Callable[[Document], Awaitable[None]]] = []


class Product(Document):
    """Default Document: no state management, no revision tracking."""

    sku: str
    price: int = 0
    stock: int = 0
    category: str = "general"
    note: str = ""

    class Settings:
        name = "gc_products"

    @before_event(Save)
    async def on_save(self) -> None:
        if ON_SAVE:
            await ON_SAVE[0](self)


class StatefulProduct(Document):
    """State-managed Document without revision tracking."""

    sku: str
    price: int = 0
    stock: int = 0

    class Settings:
        name = "gc_stateful_products"
        use_state_management = True

    @before_event(SaveChanges)
    async def on_save_changes(self) -> None:
        if ON_SAVE_CHANGES:
            await ON_SAVE_CHANGES[0](self)


class CompactProduct(Document):
    """Default Document with keep_nulls=False to cover $unset on guarded change."""

    sku: str
    price: int = 0
    stock: int = 0
    note: str | None = None

    class Settings:
        name = "gc_compact_products"
        keep_nulls = False

    @before_event(Save)
    async def on_save(self) -> None:
        if ON_SAVE:
            await ON_SAVE[0](self)


MODELS: dict[str, type[Document]] = {
    "gc_products": Product,
    "gc_stateful_products": StatefulProduct,
    "gc_compact_products": CompactProduct,
}


def _assert_revision_changed(error: BaseException) -> None:
    assert isinstance(error, RevisionChangedError)
    assert "after it was read" in error.message
    assert error.beanie_hint is not None
    assert "Read the document" in error.beanie_hint


@pytest.fixture
async def env() -> AsyncIterator[tuple[AsyncDatabase[Any], DataService]]:
    ON_SAVE.clear()
    ON_SAVE_CHANGES.clear()
    async with scratch_database("guarded_change") as db:
        await init_on(db, Product, StatefulProduct, CompactProduct)
        service = DataService(
            db,
            Policy(mode=Mode.FULL, allow_hard_delete=True),
            journal=Journal(db),
            audit=MemoryAudit(),
            models=MODELS,
            run_hooks=set(MODELS),
        )
        try:
            yield db, service
        finally:
            ON_SAVE.clear()
            ON_SAVE_CHANGES.clear()


@pytest.mark.parametrize("expected_count", [None, 1])
async def test_two_concurrent_guarded_changes_to_same_field_do_not_both_succeed(
    env: tuple[AsyncDatabase[Any], DataService],
    expected_count: int | None,
) -> None:
    db, service = env
    doc = await Product(sku="A1", price=10, stock=5).insert()
    barrier = asyncio.Barrier(2)

    async def wait_both(_item: Document) -> None:
        await barrier.wait()

    ON_SAVE.append(wait_both)
    outcomes = await asyncio.gather(
        service.change(
            "gc_products",
            {"_id": doc.id, "price": 10},
            {"price": 20},
            expected_count=expected_count,
        ),
        service.change(
            "gc_products",
            {"_id": doc.id, "price": 10},
            {"price": 30},
            expected_count=expected_count,
        ),
        return_exceptions=True,
    )
    winners = [o for o in outcomes if not isinstance(o, BaseException)]
    failures = [o for o in outcomes if isinstance(o, BaseException)]
    assert len(winners) == 1, outcomes
    assert len(failures) == 1, outcomes
    assert winners[0].matched == 1
    assert winners[0].affected == 1
    _assert_revision_changed(failures[0])
    row = await db["gc_products"].find_one({"_id": doc.id})
    assert row is not None
    expected_price = 20 if not isinstance(outcomes[0], BaseException) else 30
    assert row["price"] == expected_price


@pytest.mark.parametrize("expected_count", [None, 1])
async def test_guarded_change_does_not_clobber_concurrent_edit_to_other_field(
    env: tuple[AsyncDatabase[Any], DataService],
    expected_count: int | None,
) -> None:
    db, service = env
    doc = await Product(sku="B1", price=10, stock=5).insert()

    async def edit_stock(item: Document) -> None:
        await db["gc_products"].update_one(
            {"_id": item.id}, {"$set": {"stock": 99}}
        )

    ON_SAVE.append(edit_stock)
    result = await service.change(
        "gc_products",
        {"_id": doc.id, "price": 10},
        {"price": 20},
        expected_count=expected_count,
    )
    assert result.matched == 1
    assert result.affected == 1
    row = await db["gc_products"].find_one({"_id": doc.id})
    assert row is not None
    assert row["price"] == 20
    assert row["stock"] == 99


@pytest.mark.parametrize("expected_count", [None, 1])
async def test_concurrent_delete_between_load_and_write_does_not_resurrect_row(
    env: tuple[AsyncDatabase[Any], DataService],
    expected_count: int | None,
) -> None:
    db, service = env
    doc = await Product(sku="C1", price=10, stock=5).insert()

    async def delete_row(item: Document) -> None:
        await db["gc_products"].delete_one({"_id": item.id})

    ON_SAVE.append(delete_row)
    with pytest.raises(RevisionChangedError) as refused:
        await service.change(
            "gc_products",
            {"_id": doc.id, "price": 10},
            {"price": 20},
            expected_count=expected_count,
        )
    _assert_revision_changed(refused.value)
    assert await db["gc_products"].find_one({"_id": doc.id}) is None


@pytest.mark.parametrize("expected_count", [None, 1])
async def test_stateful_model_enforces_guard_filter_at_write(
    env: tuple[AsyncDatabase[Any], DataService],
    expected_count: int | None,
) -> None:
    db, service = env
    doc = await StatefulProduct(sku="S1", price=10, stock=5).insert()
    barrier = asyncio.Barrier(2)

    async def wait_both(_item: Document) -> None:
        await barrier.wait()

    ON_SAVE_CHANGES.append(wait_both)
    outcomes = await asyncio.gather(
        service.change(
            "gc_stateful_products",
            {"_id": doc.id, "price": 10},
            {"price": 20},
            expected_count=expected_count,
        ),
        service.change(
            "gc_stateful_products",
            {"_id": doc.id, "price": 10},
            {"price": 30},
            expected_count=expected_count,
        ),
        return_exceptions=True,
    )
    winners = [o for o in outcomes if not isinstance(o, BaseException)]
    failures = [o for o in outcomes if isinstance(o, BaseException)]
    assert len(winners) == 1, outcomes
    assert len(failures) == 1, outcomes
    assert winners[0].matched == 1
    assert winners[0].affected == 1
    _assert_revision_changed(failures[0])
    row = await db["gc_stateful_products"].find_one({"_id": doc.id})
    assert row is not None
    expected_price = 20 if not isinstance(outcomes[0], BaseException) else 30
    assert row["price"] == expected_price


async def test_guarded_many_change_rejects_row_modified_between_load_and_write(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    first = await Product(sku="M1", price=10, category="books").insert()
    second = await Product(sku="M2", price=10, category="books").insert()

    async def tamper_second(item: Document) -> None:
        if item.id == second.id:
            await db["gc_products"].update_one(
                {"_id": second.id}, {"$set": {"price": 99}}
            )

    ON_SAVE.append(tamper_second)
    with pytest.raises(RevisionChangedError) as refused:
        await service.change(
            "gc_products",
            {"category": "books", "price": 10},
            {"price": 20},
            many=True,
            expected_count=2,
        )
    _assert_revision_changed(refused.value)
    row_first = await db["gc_products"].find_one({"_id": first.id})
    row_second = await db["gc_products"].find_one({"_id": second.id})
    assert row_first is not None
    assert row_second is not None
    assert row_first["price"] == 20
    assert row_second["price"] == 99


async def test_guarded_many_change_does_not_clobber_concurrent_edit_to_other_field(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    first = await Product(
        sku="MC1", price=10, stock=5, category="books"
    ).insert()
    second = await Product(
        sku="MC2", price=10, stock=5, category="books"
    ).insert()

    async def edit_second_stock(item: Document) -> None:
        if item.id == second.id:
            await db["gc_products"].update_one(
                {"_id": second.id}, {"$set": {"stock": 99}}
            )

    ON_SAVE.append(edit_second_stock)
    result = await service.change(
        "gc_products",
        {"category": "books", "price": 10},
        {"price": 20},
        many=True,
    )
    assert result.matched == 2
    assert result.affected == 2
    row_first = await db["gc_products"].find_one({"_id": first.id})
    row_second = await db["gc_products"].find_one({"_id": second.id})
    assert row_first is not None
    assert row_second is not None
    assert (row_first["price"], row_first["stock"]) == (20, 5)
    assert (row_second["price"], row_second["stock"]) == (20, 99)


async def test_before_save_hook_mutation_is_persisted_without_clobbering_other_fields(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await Product(sku="H1", price=10, stock=5, note="initial").insert()

    async def mutate_and_race(item: Document) -> None:
        assert isinstance(item, Product)
        item.note = "hooked"
        await db["gc_products"].update_one(
            {"_id": item.id}, {"$set": {"stock": 99}}
        )

    ON_SAVE.append(mutate_and_race)
    result = await service.change(
        "gc_products",
        {"_id": doc.id, "price": 10},
        {"price": 20},
    )
    assert result.matched == 1
    assert result.affected == 1
    row = await db["gc_products"].find_one({"_id": doc.id})
    assert row is not None
    assert row["price"] == 20
    assert row["note"] == "hooked"
    assert row["stock"] == 99


async def test_guarded_change_unsets_removed_key_without_clobbering_other_fields(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    db, service = env
    doc = await CompactProduct(
        sku="U1", price=10, stock=5, note="old"
    ).insert()

    async def edit_stock(item: Document) -> None:
        await db["gc_compact_products"].update_one(
            {"_id": item.id}, {"$set": {"stock": 99}}
        )

    ON_SAVE.append(edit_stock)
    result = await service.change(
        "gc_compact_products",
        {"_id": doc.id, "note": "old"},
        {"note": None},
        expected_count=1,
    )
    assert result.matched == 1
    assert result.affected == 1
    row = await db["gc_compact_products"].find_one({"_id": doc.id})
    assert row is not None
    assert "note" not in row
    assert row["stock"] == 99


async def test_guarded_change_with_no_effective_change_writes_nothing(
    env: tuple[AsyncDatabase[Any], DataService],
) -> None:
    _, service = env
    doc = await Product(sku="N1", price=10, stock=5).insert()
    unchanged = await service.change(
        "gc_products",
        {"_id": doc.id, "price": 10},
        {"price": 10},
    )
    assert (unchanged.matched, unchanged.affected) == (1, 0)
    with pytest.raises(RevisionChangedError) as refused:
        await service.change(
            "gc_products",
            {"_id": doc.id, "price": 10},
            {"price": 10},
            expected_count=1,
        )
    assert "0 of 1" in refused.value.message
    assert refused.value.beanie_hint is not None
    assert "Read the documents" in refused.value.beanie_hint
