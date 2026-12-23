"""A reading call of the saved-query store names who reads: `user` has no
default, the whole store is read only with the explicit `user=EVERYONE`, and an
administrator sees all queries."""

import pytest

from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)

pytestmark = pytest.mark.unit

ORDERS_QUERY = {"collection": "orders", "pipeline": []}


@pytest.fixture
async def store():
    saved = QueryStore()
    await saved.asave(
        "ann_orders", ORDERS_QUERY, user="ann", on=ALL_COLLECTIONS
    )
    await saved.asave(
        "bob_orders", ORDERS_QUERY, user="bob", on=ALL_COLLECTIONS
    )
    await saved.asave("open_orders", ORDERS_QUERY, on=ALL_COLLECTIONS)
    return saved


@pytest.mark.parametrize("method", ["names", "entries"])
def test_a_list_without_a_user_is_a_type_error(store, method):
    with pytest.raises(TypeError, match="user"):
        getattr(store, method)()


@pytest.mark.parametrize("method", ["get", "describe"])
def test_a_read_of_one_query_without_a_user_is_a_type_error(store, method):
    with pytest.raises(TypeError, match="user"):
        getattr(store, method)("ann_orders")


def test_a_person_sees_own_and_open_queries(store):
    assert store.names(user="bob", on=ALL_COLLECTIONS) == [
        "bob_orders",
        "open_orders",
    ]
    assert store.names(user="ann", on=ALL_COLLECTIONS) == [
        "ann_orders",
        "open_orders",
    ]


def test_everyone_is_the_explicit_way_to_read_all(store):
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == [
        "ann_orders",
        "bob_orders",
        "open_orders",
    ]
    assert [
        entry["name"]
        for entry in store.entries(user=EVERYONE, on=ALL_COLLECTIONS)
    ] == [
        "ann_orders",
        "bob_orders",
        "open_orders",
    ]
    assert (
        store.get("ann_orders", user=EVERYONE, on=ALL_COLLECTIONS)
        == ORDERS_QUERY
    )
    assert (
        store.describe("bob_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
            "owner"
        ]
        == "bob"
    )


def test_an_administrator_still_sees_all_by_name(store):
    assert store.names(user="boss", admin=True, on=ALL_COLLECTIONS) == [
        "ann_orders",
        "bob_orders",
        "open_orders",
    ]


def test_the_sync_delete_still_works_on_a_store_without_backing(store):
    store.save("plain_orders", ORDERS_QUERY)
    store.delete("plain_orders")
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == [
        "ann_orders",
        "bob_orders",
        "open_orders",
    ]
