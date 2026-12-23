"""Saved queries with a shared backing store: multi-instance synchronization,
refresh caching, per-owner storage, orphans, validation before write, and
failure handling."""

import logging
from collections.abc import Mapping
from typing import Any

import pytest
from pymongo.errors import ServerSelectionTimeoutError

from beanie.exceptions import MalformedQueryError, QueryStoreUnavailableError
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)

pytestmark = pytest.mark.unit

BIG_ORDERS = {
    "collection": "orders",
    "pipeline": [{"$match": {"amount": {"$gt": 20}}}],
}
PRO_ORDERS = {
    "collection": "orders",
    "pipeline": [{"$match": {"plan": "pro"}}],
}


class DictBacking:
    """In-memory backing keyed by (owner, name) simulating a shared database."""

    def __init__(self) -> None:
        self.items: dict[tuple[str | None, str], dict[str, Any]] = {}
        self.fail = False
        self.loads = 0

    async def load(self) -> list[dict[str, Any]]:
        self.loads += 1
        if self.fail:
            raise ServerSelectionTimeoutError("the database is down")
        return [
            {"name": name, "ref": f"{owner}:{name}", **item}
            for (owner, name), item in self.items.items()
        ]

    async def save(self, name: str, item: Mapping[str, Any]) -> str:
        if self.fail:
            raise ServerSelectionTimeoutError("the database is down")
        self.items[item["owner"], name] = dict(item)
        return f"{item['owner']}:{name}"

    async def delete(self, ref: str) -> None:
        if self.fail:
            raise ServerSelectionTimeoutError("the database is down")
        for key in list(self.items):
            if f"{key[0]}:{key[1]}" == ref:
                del self.items[key]


@pytest.fixture
def backing() -> DictBacking:
    return DictBacking()


def store_on(backing: DictBacking, **options: Any) -> QueryStore:
    return QueryStore(backing=backing, **options)


async def test_a_saved_query_is_written_through_and_found_by_another_instance(
    backing: DictBacking,
) -> None:
    first = store_on(backing)
    second = store_on(backing)
    await first.asave(
        "big_orders",
        BIG_ORDERS,
        "big orders",
        user="ann_id",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    assert backing.items["ann_id", "big_orders"]["owner"] == "ann_id"
    assert backing.items["ann_id", "big_orders"]["owner_name"] == "ann"
    assert backing.items["ann_id", "big_orders"]["description"] == "big orders"
    await second.refresh(max_age=0)
    assert second.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["big_orders"]
    assert (
        second.get("big_orders", user=EVERYONE, on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )
    assert (
        second.describe("big_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
            "owner"
        ]
        == "ann_id"
    )
    assert (
        second.describe("big_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
            "owner_label"
        ]
        == "ann"
    )


async def test_a_query_deleted_elsewhere_disappears_here(
    backing: DictBacking,
) -> None:
    first = store_on(backing)
    second = store_on(backing)
    await first.asave(
        "big_orders", BIG_ORDERS, user="ann_id", on=ALL_COLLECTIONS
    )
    await second.refresh(max_age=0)
    await first.adelete("big_orders", user="ann_id", on=ALL_COLLECTIONS)
    await second.refresh(max_age=0)
    assert second.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


async def test_refreshing_is_cached_for_a_short_time(
    backing: DictBacking,
) -> None:
    now = [100.0]
    store = store_on(backing, clock=lambda: now[0])
    await store.refresh()
    await store.refresh()
    assert backing.loads == 1
    now[0] += 3.0
    await store.refresh()
    assert backing.loads == 2
    await store.refresh(max_age=0)
    assert backing.loads == 3


async def test_ownership_and_visibility_survive_refresh_in_another_instance(
    backing: DictBacking,
) -> None:
    writer = store_on(backing)
    await writer.asave(
        "big_orders",
        BIG_ORDERS,
        user="ann_id",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    reader = store_on(backing)
    await reader.refresh(max_age=0)
    assert (
        reader.get("big_orders", user="ann_id", on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )
    assert (
        reader.get("big_orders", user="boss", admin=True, on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )
    assert (
        reader.describe("big_orders", user="ann_id", on=ALL_COLLECTIONS)[
            "owner"
        ]
        == "ann_id"
    )
    with pytest.raises(
        MalformedQueryError, match="no saved query 'big_orders'"
    ) as caught:
        reader.get("big_orders", user="bob_id", on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint == "Saved queries: none."
    await reader.adelete(
        "big_orders", user="boss", admin=True, on=ALL_COLLECTIONS
    )
    assert backing.items == {}


async def test_two_people_may_keep_the_same_name(
    backing: DictBacking,
) -> None:
    store = store_on(backing)
    await store.asave(
        "big_orders",
        BIG_ORDERS,
        user="ann_id",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    await store.asave(
        "big_orders",
        PRO_ORDERS,
        user="bob_id",
        owner_name="bob",
        on=ALL_COLLECTIONS,
    )
    assert set(backing.items) == {
        ("ann_id", "big_orders"),
        ("bob_id", "big_orders"),
    }
    assert (
        store.get("big_orders", user="ann_id", on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )
    assert (
        store.get("big_orders", user="bob_id", on=ALL_COLLECTIONS)
        == PRO_ORDERS
    )
    assert store.names(user="ann_id", on=ALL_COLLECTIONS) == ["big_orders"]
    assert store.names(user="bob_id", on=ALL_COLLECTIONS) == ["big_orders"]


async def test_saving_a_name_again_replaces_the_query_of_that_person(
    backing: DictBacking,
) -> None:
    store = store_on(backing)
    await store.asave(
        "big_orders",
        BIG_ORDERS,
        "old",
        user="ann_id",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    await store.asave(
        "big_orders",
        PRO_ORDERS,
        "new",
        user="bob_id",
        owner_name="bob",
        on=ALL_COLLECTIONS,
    )
    await store.asave(
        "big_orders",
        PRO_ORDERS,
        "newer",
        user="ann_id",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    assert (
        store.get("big_orders", user="ann_id", on=ALL_COLLECTIONS)
        == PRO_ORDERS
    )
    assert store.describe("big_orders", user="ann_id", on=ALL_COLLECTIONS)[
        "description"
    ] == ("newer")
    assert (
        store.get("big_orders", user="bob_id", on=ALL_COLLECTIONS)
        == PRO_ORDERS
    )
    assert (
        store.describe("big_orders", user="bob_id", on=ALL_COLLECTIONS)[
            "description"
        ]
        == "new"
    )


async def test_an_administrator_saving_a_taken_name_gets_a_query_of_their_own(
    backing: DictBacking,
) -> None:
    store = store_on(backing)
    await store.asave(
        "big_orders",
        BIG_ORDERS,
        user="ann_id",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    await store.asave(
        "big_orders",
        PRO_ORDERS,
        user="boss",
        owner_name="the boss",
        on=ALL_COLLECTIONS,
    )
    assert (
        store.get("big_orders", user="ann_id", on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )
    assert (
        backing.items["ann_id", "big_orders"]["query"]["pipeline"]
        == BIG_ORDERS["pipeline"]
    )
    assert backing.items["boss", "big_orders"]["owner"] == "boss"


async def test_an_orphan_is_shown_to_an_administrator_only(
    backing: DictBacking,
) -> None:
    backing.items["gone", "legacy_report"] = {
        "query": BIG_ORDERS,
        "description": None,
        "owner": "gone",
        "owner_name": "ana",
        "orphan": True,
    }
    store = store_on(backing)
    await store.refresh(max_age=0)
    assert store.names(user="ann_id", on=ALL_COLLECTIONS) == []
    assert store.names(user="boss", admin=True, on=ALL_COLLECTIONS) == [
        "legacy_report"
    ]
    assert store.entries(user="boss", admin=True, on=ALL_COLLECTIONS)[0][
        "owner_label"
    ] == ("(deleted user ana)")
    with pytest.raises(
        MalformedQueryError, match="no saved query 'legacy_report'"
    ) as caught:
        store.get("legacy_report", user="other_user", on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint == "Saved queries: none."
    copied = store.get(
        "legacy_report", user="boss", admin=True, on=ALL_COLLECTIONS
    )
    await store.asave(
        "legacy_report",
        copied,
        user="boss",
        owner_name="the boss",
        on=ALL_COLLECTIONS,
    )
    assert (
        store.get("legacy_report", user="boss", on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )
    await store.adelete(
        "gone/legacy_report", user="boss", admin=True, on=ALL_COLLECTIONS
    )
    assert store.names(user="boss", on=ALL_COLLECTIONS) == ["legacy_report"]


async def test_a_write_that_fails_leaves_nothing_behind(
    backing: DictBacking,
) -> None:
    store = store_on(backing)
    await store.asave(
        "big_orders", BIG_ORDERS, user="ann_id", on=ALL_COLLECTIONS
    )
    backing.fail = True
    with pytest.raises(
        QueryStoreUnavailableError, match="could not be saved"
    ) as caught:
        await store.asave(
            "pro_orders", PRO_ORDERS, user="ann_id", on=ALL_COLLECTIONS
        )
    assert caught.value.beanie_hint is not None
    assert "read the service collection" in caught.value.beanie_hint
    with pytest.raises(
        QueryStoreUnavailableError, match="could not be saved"
    ) as caught:
        await store.asave(
            "big_orders", PRO_ORDERS, user="ann_id", on=ALL_COLLECTIONS
        )
    assert caught.value.beanie_hint is not None
    assert "read the service collection" in caught.value.beanie_hint
    with pytest.raises(
        QueryStoreUnavailableError, match="could not be removed"
    ) as caught:
        await store.adelete("big_orders", user="ann_id", on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    assert "read the service collection" in caught.value.beanie_hint
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["big_orders"]
    assert (
        store.get("big_orders", user=EVERYONE, on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )


async def test_a_database_that_cannot_be_read_keeps_what_was_known(
    backing: DictBacking,
) -> None:
    store = store_on(backing)
    await store.asave(
        "big_orders", BIG_ORDERS, user="ann_id", on=ALL_COLLECTIONS
    )
    backing.fail = True
    await store.refresh(max_age=0)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["big_orders"]


async def test_a_bad_stored_query_is_skipped_and_the_rest_load(
    backing: DictBacking,
) -> None:
    backing.items["corrupt_owner", "bad_row"] = {
        "query": {"collection": 5},
        "description": None,
        "owner": "corrupt_owner",
    }
    backing.items["ann_id", "good_row"] = {
        "query": BIG_ORDERS,
        "description": None,
        "owner": "ann_id",
    }
    store = store_on(backing)
    await store.refresh(max_age=0)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["good_row"]
    assert store.skipped == ["bad_row"]


async def test_a_query_is_checked_before_it_is_written(
    backing: DictBacking,
) -> None:
    store = store_on(backing)
    with pytest.raises(
        MalformedQueryError, match="needs 'collection'"
    ) as caught:
        await store.asave(
            "bad_query", {"collection": 5}, user="ann_id", on=ALL_COLLECTIONS
        )
    assert caught.value.beanie_hint is not None
    assert '"collection": "orders"' in caught.value.beanie_hint
    with pytest.raises(
        MalformedQueryError, match="not a usable name"
    ) as caught:
        await store.asave(
            "no spaces", BIG_ORDERS, user="ann_id", on=ALL_COLLECTIONS
        )
    assert caught.value.beanie_hint is not None
    assert "1 to 64" in caught.value.beanie_hint
    with pytest.raises(
        MalformedQueryError, match="not a usable name"
    ) as caught:
        await store.asave(
            "owner/name", BIG_ORDERS, user="ann_id", on=ALL_COLLECTIONS
        )
    assert caught.value.beanie_hint is not None
    assert "1 to 64" in caught.value.beanie_hint
    assert backing.items == {}


async def test_the_memory_only_store_works_the_same_way() -> None:
    store = QueryStore()
    await store.asave(
        "big_orders", BIG_ORDERS, user="ann_id", on=ALL_COLLECTIONS
    )
    await store.refresh()
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["big_orders"]
    with pytest.raises(
        MalformedQueryError, match="no saved query 'big_orders'"
    ) as caught:
        await store.adelete("big_orders", user="bob_id", on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint == "Saved queries: none."
    await store.adelete("big_orders", user="ann_id", on=ALL_COLLECTIONS)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


async def test_a_failed_refresh_keeps_the_last_error_and_logs_it(
    backing: DictBacking, caplog: pytest.LogCaptureFixture
) -> None:
    store = store_on(backing)
    backing.fail = True
    with caplog.at_level(logging.WARNING, logger="beanie.platform.explore"):
        await store.refresh(max_age=0)
    assert store.last_error == "ServerSelectionTimeoutError"
    assert "the database is down" in caplog.text
    backing.fail = False
    await store.refresh(max_age=0)
    assert store.last_error is None
