"""Basic operations on saved queries: validation, listing, describing,
deleting, JSON round-tripping, defensive copies, description limits,
last-write-wins replacement, and running a saved query against MongoDB."""

from typing import Any

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import MalformedQueryError
from beanie.platform.access._policy import Policy
from beanie.platform.access._query_run import QueryRunner
from beanie.platform.access._service import DataService
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    MAX_DESCRIPTION,
    QueryStore,
)
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Order(Document):
    amount: int = 0
    plan: str = ""

    class Settings:
        name = "orders"


BIG_ORDERS = {
    "collection": "orders",
    "pipeline": [{"$match": {"amount": {"$gt": 20}}}],
}
FIRST_LIMIT = {"collection": "orders", "pipeline": [{"$limit": 1}]}
SECOND_LIMIT = {"collection": "orders", "pipeline": [{"$limit": 2}]}


def test_unknown_names_suggest_a_close_one() -> None:
    store = QueryStore()
    store.save("big_orders", BIG_ORDERS)
    with pytest.raises(
        MalformedQueryError, match="did you mean 'big_orders'"
    ) as caught:
        store.get("big_ordres", user=EVERYONE, on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint == "Saved queries: big_orders."

    with pytest.raises(
        MalformedQueryError, match="no saved query 'other'"
    ) as caught:
        store.get("other", user=EVERYONE, on=ALL_COLLECTIONS)
    assert "did you mean" not in str(caught.value)
    assert caught.value.beanie_hint == "Saved queries: big_orders."


def test_saving_validates_the_query() -> None:
    store = QueryStore()
    with pytest.raises(MalformedQueryError, match=r"pipeline\[0\]") as caught:
        store.save("bad_query", {"collection": "orders", "pipeline": [5]})
    assert caught.value.beanie_hint is not None
    assert "Write every stage as an object" in caught.value.beanie_hint
    assert "bad_query" not in store.names(user=EVERYONE, on=ALL_COLLECTIONS)


def test_names_are_checked() -> None:
    store = QueryStore()
    for bad in ("", "has space", "first/second", "n" * 65, "n" * 100):
        with pytest.raises(
            MalformedQueryError, match="not a usable name"
        ) as caught:
            store.save(bad, BIG_ORDERS)
        assert caught.value.beanie_hint is not None
        assert "1 to 64" in caught.value.beanie_hint

    max_name = "n" * 64
    store.save(max_name, BIG_ORDERS)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == [max_name]


def test_description_at_max_length_is_accepted() -> None:
    store = QueryStore()
    note = "d" * MAX_DESCRIPTION
    store.save("big_orders", BIG_ORDERS, description=note)
    assert (
        store.describe("big_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
            "description"
        ]
        == note
    )


@pytest.mark.parametrize(
    "bad_description",
    ["d" * (MAX_DESCRIPTION + 1), 42, ["note"]],
    ids=["too_long", "int", "list"],
)
def test_description_over_max_length_or_non_text_is_refused(
    bad_description: Any,
) -> None:
    store = QueryStore()
    with pytest.raises(
        MalformedQueryError,
        match=f"at most {MAX_DESCRIPTION} characters",
    ) as caught:
        store.save("big_orders", BIG_ORDERS, description=bad_description)
    assert caught.value.beanie_hint is not None
    assert "short note" in caught.value.beanie_hint
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


def test_listing_describing_and_deleting() -> None:
    store = QueryStore()
    store.save("big_orders", BIG_ORDERS, description="orders above 20")
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["big_orders"]
    assert store.describe("big_orders", user=EVERYONE, on=ALL_COLLECTIONS) == {
        "name": "big_orders",
        "description": "orders above 20",
        "owner": None,
        "owner_label": "nobody",
        "query": BIG_ORDERS,
    }
    store.delete("big_orders")
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []
    with pytest.raises(
        MalformedQueryError, match="no saved query 'big_orders'"
    ) as caught:
        store.delete("big_orders")
    assert caught.value.beanie_hint == "Saved queries: none."


def test_stores_round_trip_through_json() -> None:
    store = QueryStore()
    store.save("big_orders", BIG_ORDERS, description="orders above 20")
    store.save("all_orders", {"collection": "orders"})
    again = QueryStore.loads(store.dumps())
    assert again.names(user=EVERYONE, on=ALL_COLLECTIONS) == [
        "all_orders",
        "big_orders",
    ]
    assert (
        again.get("big_orders", user=EVERYONE, on=ALL_COLLECTIONS)
        == BIG_ORDERS
    )
    assert (
        again.describe("big_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
            "description"
        ]
        == "orders above 20"
    )


def test_the_stored_query_is_a_copy() -> None:
    store = QueryStore()
    query: dict[str, Any] = {
        "collection": "orders",
        "pipeline": [{"$limit": 1}],
    }
    store.save("recent_orders", query)
    query["pipeline"].append({"$limit": 2})
    assert (
        len(
            store.get("recent_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
                "pipeline"
            ]
        )
        == 1
    )
    store.get("recent_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
        "pipeline"
    ].clear()
    assert (
        len(
            store.get("recent_orders", user=EVERYONE, on=ALL_COLLECTIONS)[
                "pipeline"
            ]
        )
        == 1
    )


def test_only_the_known_keys_are_kept() -> None:
    store = QueryStore()
    store.save("limited_orders", {"collection": "orders", "limit": 3})
    assert store.get("limited_orders", user=EVERYONE, on=ALL_COLLECTIONS) == {
        "collection": "orders",
        "pipeline": [],
        "limit": 3,
    }


async def test_the_last_write_wins_without_an_error() -> None:
    store = QueryStore()
    await store.asave("daily", FIRST_LIMIT, user="ann", on=ALL_COLLECTIONS)
    await store.asave("daily", SECOND_LIMIT, user="ann", on=ALL_COLLECTIONS)
    assert (
        store.get("daily", user=EVERYONE, on=ALL_COLLECTIONS) == SECOND_LIMIT
    )
    assert store.names(user="ann", on=ALL_COLLECTIONS) == ["daily"]


async def test_saved_queries_run() -> None:
    async with scratch_database("query_store") as database:
        await init_on(database, Order)
        await database["orders"].insert_many(
            [
                {"amount": 10, "plan": "free"},
                {"amount": 30, "plan": "pro"},
                {"amount": 50, "plan": "pro"},
            ]
        )
        store = QueryStore()
        store.save("big_orders", BIG_ORDERS)
        runner = QueryRunner(
            DataService(
                database,
                Policy(mode=Mode.READ_ONLY),
                models={"orders": Order},
            )
        )
        result = await runner.run(
            store.get("big_orders", user=EVERYONE, on=ALL_COLLECTIONS)
        )
        assert sorted(doc["amount"] for doc in result.page.documents) == [
            30,
            50,
        ]
        assert result.to_dict()["query"]["pipeline"] == BIG_ORDERS["pipeline"]
