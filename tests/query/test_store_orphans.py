"""Orphaned saved queries: an administrator copies an orphan into their own
ownership with get and asave without modifying the orphan."""

import json

import pytest

from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)

pytestmark = pytest.mark.unit

ORDER_QUERY = {"collection": "orders", "pipeline": []}


async def test_an_administrator_copies_an_orphan_with_get_and_asave() -> None:
    store = QueryStore.loads(
        json.dumps(
            {
                "queries": [
                    {
                        "name": "daily",
                        "query": ORDER_QUERY,
                        "owner": "gone",
                        "owner_name": "Gone",
                        "orphan": True,
                    }
                ]
            }
        )
    )
    before = store.entries(user="boss", admin=True, on=ALL_COLLECTIONS)
    assert len(before) == 1
    assert before[0]["owner"] == "gone"
    assert before[0]["orphan"] is True
    assert before[0]["owner_label"] == "(deleted user Gone)"

    query = store.get("daily", user="boss", admin=True, on=ALL_COLLECTIONS)
    await store.asave(
        "daily", query, user="boss", owner_name="Boss", on=ALL_COLLECTIONS
    )

    by_owner = {
        entry["owner"]: entry
        for entry in store.entries(user=EVERYONE, on=ALL_COLLECTIONS)
    }
    assert set(by_owner) == {"gone", "boss"}
    assert by_owner["gone"]["orphan"] is True
    assert by_owner["boss"]["orphan"] is False
    assert (
        store.get("gone/daily", user="boss", admin=True, on=ALL_COLLECTIONS)
        == ORDER_QUERY
    )
    assert (
        store.get("boss/daily", user="boss", admin=True, on=ALL_COLLECTIONS)
        == ORDER_QUERY
    )
