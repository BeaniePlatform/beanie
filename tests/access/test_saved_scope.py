"""One rule decides which saved queries a reader loads and sees, for the MCP
server and for the admin panel alike: a person reads their own and the
shared ones, an administrator reads all."""

from __future__ import annotations

from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.platform.access._saved_queries import (
    ReaderStores,
    ServiceBacking,
)
from beanie.platform.explore._store import QueryStore
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

COUNT = {"collection": "orders", "pipeline": [{"$count": "n"}]}
ON = {"orders"}


async def _kept(db: AsyncDatabase[Any]) -> QueryStore:
    store = QueryStore(backing=ServiceBacking(db))
    for owner in ("ann", "bob", None):
        await store.asave(
            f"by_{owner or 'nobody'}", COUNT, None, user=owner, on=ON
        )
    return store


async def test_a_person_loads_only_their_own_and_the_shared_queries() -> None:
    async with scratch_database("saved_scope") as db:
        store = await _kept(db)
        mine = ReaderStores(store).of("ann", False)
        await mine.refresh(0)
        assert mine.names(user="ann", on=ON) == ["by_ann", "by_nobody"]
        # what was never loaded cannot be shown, whatever the filter says
        assert mine.names(user=None, admin=True, on=ON) == [
            "by_ann",
            "by_nobody",
        ]


async def test_an_administrator_keeps_the_store_that_loads_everything() -> (
    None
):
    async with scratch_database("saved_scope_admin") as db:
        store = await _kept(db)
        assert ReaderStores(store).of("root", True) is store
        await store.refresh(0)
        assert len(store.names(user="root", admin=True, on=ON)) == 3


def test_a_store_without_a_backing_is_kept_as_it_is() -> None:
    store = QueryStore()
    assert ReaderStores(store).of("ann", False) is store


async def test_the_store_of_a_person_is_made_once() -> None:
    async with scratch_database("saved_scope_once") as db:
        readers = ReaderStores(await _kept(db))
        assert readers.of("ann", False) is readers.of("ann", False)
        assert readers.of("ann", False) is not readers.of("bob", False)
