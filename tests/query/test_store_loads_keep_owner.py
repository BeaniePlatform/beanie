"""`QueryStore.loads(text, keep_owner=False)` does not lose a query silently:
two queries of different owners with the same name raise a `MalformedQueryError`
that names every clashing query and explains how to resolve it, while distinct
rows load without owner labels or orphan markers."""

import json

import pytest

from beanie.exceptions import BeanieError, MalformedQueryError
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)

pytestmark = pytest.mark.unit

ORDERS_QUERY = {"collection": "orders", "pipeline": []}


async def _dump(*rows):
    store = QueryStore()
    for name, owner in rows:
        await store.asave(
            name,
            ORDERS_QUERY,
            user=owner,
            owner_name=owner,
            on=ALL_COLLECTIONS,
        )
    return store.dumps()


async def test_two_queries_with_one_name_are_an_error_with_a_hint():
    text = await _dump(("daily", "ann"), ("daily", "bob"))
    with pytest.raises(MalformedQueryError) as caught:
        QueryStore.loads(text, keep_owner=False)
    assert isinstance(caught.value, BeanieError)
    assert 'two queries are called "daily"' in str(caught.value)
    assert "keep_owner=True" in str(caught.value.beanie_hint)
    assert "rename" in str(caught.value.beanie_hint)


async def test_the_error_names_every_clashing_name_once():
    text = await _dump(
        ("daily", "ann"),
        ("daily", "bob"),
        ("daily", "carol"),
        ("weekly", "ann"),
        ("weekly", "bob"),
        ("monthly", "ann"),
    )
    with pytest.raises(MalformedQueryError) as caught:
        QueryStore.loads(text, keep_owner=False)
    message = str(caught.value)
    assert message.count('"daily"') == 1
    assert message.count('"weekly"') == 1
    assert '"monthly"' not in message
    assert "keep_owner=True" in str(caught.value.beanie_hint)
    assert "rename" in str(caught.value.beanie_hint)


async def test_the_same_names_load_with_keep_owner_true():
    text = await _dump(("daily", "ann"), ("daily", "bob"))
    store = QueryStore.loads(text)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == [
        "ann/daily",
        "bob/daily",
    ]
    assert (
        store.describe("ann/daily", user=EVERYONE, on=ALL_COLLECTIONS)["owner"]
        == "ann"
    )
    assert (
        store.describe("bob/daily", user=EVERYONE, on=ALL_COLLECTIONS)["owner"]
        == "bob"
    )


async def test_different_names_load_without_owners_and_without_labels():
    text = await _dump(("first_report", "ann"), ("second_report", "bob"))
    rows = json.loads(text)
    rows["queries"][1]["orphan"] = True
    store = QueryStore.loads(json.dumps(rows), keep_owner=False)
    for name in ("first_report", "second_report"):
        described = store.describe(name, user=EVERYONE, on=ALL_COLLECTIONS)
        assert described["owner"] is None
        assert described["owner_label"] == "nobody"
    assert [
        entry["orphan"]
        for entry in store.entries(user=EVERYONE, on=ALL_COLLECTIONS)
    ] == [
        False,
        False,
    ]
