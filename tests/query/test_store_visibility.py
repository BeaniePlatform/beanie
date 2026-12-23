"""Visibility, ownership, administrator addressing, and JSON owner
preservation for saved queries."""

import json

import pytest

from beanie.exceptions import MalformedQueryError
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
SORTED_ORDERS = {
    "collection": "orders",
    "pipeline": [{"$sort": {"priority": -1, "amount": 1}}],
}


@pytest.fixture
async def store() -> QueryStore:
    found = QueryStore()
    await found.asave(
        "ann_orders", BIG_ORDERS, "mine", user="ann", on=ALL_COLLECTIONS
    )
    await found.asave(
        "bob_orders", SORTED_ORDERS, user="bob", on=ALL_COLLECTIONS
    )
    await found.asave("open_orders", BIG_ORDERS, on=ALL_COLLECTIONS)
    return found


def test_a_reader_sees_own_queries_and_the_open_ones(
    store: QueryStore,
) -> None:
    assert store.names(user="ann", on=ALL_COLLECTIONS) == [
        "ann_orders",
        "open_orders",
    ]
    assert store.names(user="bob", on=ALL_COLLECTIONS) == [
        "bob_orders",
        "open_orders",
    ]


async def test_an_administrator_sees_and_deletes_any_query(
    store: QueryStore,
) -> None:
    assert store.names(user="boss", admin=True, on=ALL_COLLECTIONS) == [
        "ann_orders",
        "bob_orders",
        "open_orders",
    ]
    assert (
        store.get("bob_orders", user="boss", admin=True, on=ALL_COLLECTIONS)
        == SORTED_ORDERS
    )
    with pytest.raises(
        MalformedQueryError, match="no saved query 'bob_orders'"
    ) as caught:
        await store.adelete("bob_orders", user="ann", on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    assert "ann_orders" in caught.value.beanie_hint
    assert "bob_orders" not in caught.value.beanie_hint
    await store.adelete(
        "bob_orders", user="boss", admin=True, on=ALL_COLLECTIONS
    )
    assert store.names(user="boss", admin=True, on=ALL_COLLECTIONS) == [
        "ann_orders",
        "open_orders",
    ]


def test_the_store_itself_sees_all(store: QueryStore) -> None:
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == [
        "ann_orders",
        "bob_orders",
        "open_orders",
    ]


async def test_no_text_of_the_store_names_another_owner() -> None:
    store = QueryStore()
    await store.asave(
        "secret-plan",
        BIG_ORDERS,
        user="user_alpha",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    texts: list[str] = []
    for call in (
        lambda: store.get("secret-plan", user="user_beta", on=ALL_COLLECTIONS),
        lambda: store.describe(
            "secret-plan", user="user_beta", on=ALL_COLLECTIONS
        ),
    ):
        with pytest.raises(
            MalformedQueryError, match="no saved query 'secret-plan'"
        ) as caught:
            call()
        assert caught.value.beanie_hint is not None
        texts.append(str(caught.value) + caught.value.beanie_hint)
    with pytest.raises(
        MalformedQueryError, match="no saved query 'secret-plan'"
    ) as caught:
        await store.adelete(
            "secret-plan", user="user_beta", on=ALL_COLLECTIONS
        )
    assert caught.value.beanie_hint is not None
    texts.append(str(caught.value) + caught.value.beanie_hint)
    for text in texts:
        assert "ann" not in text
        assert "user_alpha" not in text
        assert "secret-plan" in text
        assert "another person" not in text


def test_the_hint_lists_only_visible_names(store: QueryStore) -> None:
    with pytest.raises(
        MalformedQueryError, match="no saved query 'nope'"
    ) as caught:
        store.get("nope", user="ann", on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    text = str(caught.value) + caught.value.beanie_hint
    assert "ann_orders" in text
    assert "bob_orders" not in text


async def test_a_name_another_person_holds_is_no_business_of_anyone_else(
    store: QueryStore,
) -> None:
    await store.asave("bob_orders", BIG_ORDERS, user="ann", on=ALL_COLLECTIONS)
    assert (
        store.get("bob_orders", user="ann", on=ALL_COLLECTIONS) == BIG_ORDERS
    )
    assert (
        store.get("bob_orders", user="bob", on=ALL_COLLECTIONS)
        == SORTED_ORDERS
    )
    await store.adelete("bob_orders", user="ann", on=ALL_COLLECTIONS)
    assert (
        store.get("bob_orders", user="bob", on=ALL_COLLECTIONS)
        == SORTED_ORDERS
    )
    with pytest.raises(
        MalformedQueryError, match="no saved query 'bob_orders'"
    ) as caught:
        await store.adelete("bob_orders", user="ann", on=ALL_COLLECTIONS)
    assert "bob" not in str(caught.value).replace("bob_orders", "")
    assert caught.value.beanie_hint is not None
    assert "bob" not in caught.value.beanie_hint


async def test_a_query_without_an_owner_is_open_to_everyone() -> None:
    store = QueryStore()
    await store.asave("shared_orders", BIG_ORDERS, on=ALL_COLLECTIONS)
    assert (
        store.get("shared_orders", user="user_beta", on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )
    await store.asave(
        "shared_orders", PRO_ORDERS, user="user_alpha", on=ALL_COLLECTIONS
    )
    assert (
        store.get("shared_orders", user="user_alpha", on=ALL_COLLECTIONS)
        == PRO_ORDERS
    )
    await store.adelete("shared_orders", user="user_gamma", on=ALL_COLLECTIONS)
    assert (
        store.get("shared_orders", user="user_alpha", on=ALL_COLLECTIONS)
        == PRO_ORDERS
    )


async def test_an_administrator_sees_every_owner_of_a_name() -> None:
    store = QueryStore()
    await store.asave(
        "big_orders",
        BIG_ORDERS,
        user="user_alpha",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    await store.asave(
        "big_orders",
        PRO_ORDERS,
        user="user_beta",
        owner_name="bob",
        on=ALL_COLLECTIONS,
    )
    await store.asave(
        "solo_orders",
        BIG_ORDERS,
        user="user_beta",
        owner_name="bob",
        on=ALL_COLLECTIONS,
    )
    assert store.names(user="boss", admin=True, on=ALL_COLLECTIONS) == [
        "user_alpha/big_orders",
        "user_beta/big_orders",
        "solo_orders",
    ]
    rows = store.entries(user="boss", admin=True, on=ALL_COLLECTIONS)
    assert [(row["address"], row["owner_label"]) for row in rows] == [
        ("user_alpha/big_orders", "ann"),
        ("user_beta/big_orders", "bob"),
        ("solo_orders", "bob"),
    ]
    mine = store.entries(user="user_alpha", on=ALL_COLLECTIONS)
    assert [row["address"] for row in mine] == ["big_orders"]


async def test_an_administrator_addresses_one_by_id_or_by_owner_name() -> None:
    store = QueryStore()
    await store.asave(
        "big_orders",
        BIG_ORDERS,
        user="user_alpha",
        owner_name="ann",
        on=ALL_COLLECTIONS,
    )
    await store.asave(
        "big_orders",
        PRO_ORDERS,
        user="user_beta",
        owner_name="bob",
        on=ALL_COLLECTIONS,
    )
    assert store.get(
        "user_alpha/big_orders", user="boss", admin=True, on=ALL_COLLECTIONS
    ) == (BIG_ORDERS)
    assert (
        store.get(
            "bob/big_orders", user="boss", admin=True, on=ALL_COLLECTIONS
        )
        == PRO_ORDERS
    )
    with pytest.raises(
        MalformedQueryError, match="several saved queries"
    ) as caught:
        store.get("big_orders", user="boss", admin=True, on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    assert "ann" in caught.value.beanie_hint
    assert "bob" in caught.value.beanie_hint
    assert "user_alpha/big_orders" in caught.value.beanie_hint
    await store.adelete(
        "user_beta/big_orders", user="boss", admin=True, on=ALL_COLLECTIONS
    )
    assert (
        store.get("big_orders", user="boss", admin=True, on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )


def test_dumps_and_loads_keep_the_owner(store: QueryStore) -> None:
    again = QueryStore.loads(store.dumps())
    assert (
        again.describe("ann_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
            "owner"
        ]
        == "ann"
    )
    assert again.names(user="bob", on=ALL_COLLECTIONS) == [
        "bob_orders",
        "open_orders",
    ]
    assert (
        again.describe("open_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
            "owner"
        ]
        is None
    )

    legacy_mapping = json.dumps(
        {"queries": {"big_orders": {"query": BIG_ORDERS, "description": None}}}
    )
    assert (
        QueryStore.loads(legacy_mapping).describe(
            "big_orders", user=EVERYONE, on=ALL_COLLECTIONS
        )["owner"]
        is None
    )

    owned = json.dumps(
        {
            "queries": [
                {"name": "shared", "query": BIG_ORDERS, "owner": "user_alpha"},
                {"name": "shared", "query": PRO_ORDERS, "owner": "user_beta"},
            ]
        }
    )
    both = QueryStore.loads(owned)
    assert (
        both.get("shared", user="user_alpha", on=ALL_COLLECTIONS) == BIG_ORDERS
    )
    assert (
        both.get("shared", user="user_beta", on=ALL_COLLECTIONS) == PRO_ORDERS
    )


def test_loads_can_drop_the_owner_when_told_to(store: QueryStore) -> None:
    again = QueryStore.loads(store.dumps(), keep_owner=False)
    assert (
        again.describe("ann_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
            "owner"
        ]
        is None
    )


def test_the_key_order_of_a_sort_survives_dumps_and_loads(
    store: QueryStore,
) -> None:
    again = QueryStore.loads(store.dumps())
    sort = again.get("bob_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
        "pipeline"
    ][0]["$sort"]
    assert list(sort) == ["priority", "amount"]
    rows = json.loads(store.dumps())["queries"]
    saved = next(row for row in rows if row["name"] == "bob_orders")["query"]
    assert list(saved["pipeline"][0]["$sort"]) == ["priority", "amount"]
