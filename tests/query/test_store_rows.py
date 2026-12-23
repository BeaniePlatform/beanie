"""Row serialization and validation for `QueryStore`: `loads` rejects every bad
file or row shape with `MalformedQueryError`, a hint, and the row path;
`refresh` skips unreadable backing rows and records their names; descriptions
enforce `MAX_DESCRIPTION`; and names are returned sorted."""

import json

import pytest

from beanie.exceptions import BeanieError, MalformedQueryError
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    MAX_DESCRIPTION,
    QueryStore,
)

pytestmark = pytest.mark.unit

ORDERS_QUERY = {"collection": "orders", "pipeline": []}


def file_with(*rows):
    return json.dumps({"queries": list(rows)})


BAD = {
    "not json": ("not json", "not valid JSON", "dumps", None),
    "top level is a list": (
        "[]",
        'JSON object with a "queries" list',
        '{"queries": [...]}',
        None,
    ),
    "queries is a number": (
        '{"queries": 5}',
        '"queries" must be a list of queries',
        '{"queries": [{"name":',
        "queries",
    ),
    "queries is a dict of numbers": (
        '{"queries": {"paid": 5}}',
        "must be an object",
        '{"name": "...", "query": {...}}',
        "queries[0]",
    ),
    "a row is a number": (
        '{"queries": [5]}',
        "must be an object",
        '{"name": "...", "query": {...}}',
        "queries[0]",
    ),
    "row without name": (
        file_with({"query": ORDERS_QUERY}),
        "needs a name that is text",
        '"name":',
        "queries[0]",
    ),
    "name is a number": (
        file_with({"name": 5, "query": ORDERS_QUERY}),
        "needs a name that is text",
        '"name":',
        "queries[0]",
    ),
    "row without query": (
        file_with({"name": "paid"}),
        "needs a query",
        '"query":',
        "queries[0]",
    ),
    "owner is a list": (
        file_with({"name": "paid", "query": ORDERS_QUERY, "owner": ["ann"]}),
        "owner must be text or empty, got list",
        '"owner":',
        "queries[0]",
    ),
    "owner is a number": (
        file_with({"name": "paid", "query": ORDERS_QUERY, "owner": 5}),
        "owner must be text or empty, got int",
        '"owner":',
        "queries[0]",
    ),
    "owner_name is a number": (
        file_with(
            {
                "name": "paid",
                "query": ORDERS_QUERY,
                "owner": "ann",
                "owner_name": 5,
            }
        ),
        "owner_name must be text or empty, got int",
        '"owner_name":',
        "queries[0]",
    ),
}


@pytest.mark.parametrize(
    "text, expected_message, expected_hint, expected_path",
    BAD.values(),
    ids=BAD.keys(),
)
def test_a_wrong_file_is_a_beanie_error_with_a_hint(
    text, expected_message, expected_hint, expected_path
):
    with pytest.raises(MalformedQueryError) as caught:
        QueryStore.loads(text)
    assert isinstance(caught.value, BeanieError)
    assert expected_message in str(caught.value)
    assert expected_hint in str(caught.value.beanie_hint)
    assert caught.value.path == expected_path


def test_the_error_names_the_row():
    text = file_with(
        {"name": "ok", "query": ORDERS_QUERY},
        {"name": "bad", "query": ORDERS_QUERY, "owner": 5},
    )
    with pytest.raises(
        MalformedQueryError, match="owner must be text or empty, got int"
    ) as caught:
        QueryStore.loads(text)
    assert caught.value.path == "queries[1]"
    assert "queries[1]" in str(caught.value)
    assert '"owner":' in str(caught.value.beanie_hint)


def test_a_row_with_a_bad_query_names_the_row_too():
    text = file_with({"name": "paid", "query": {"collection": 5}})
    with pytest.raises(MalformedQueryError, match="collection") as caught:
        QueryStore.loads(text)
    assert caught.value.path == "queries[0]"
    assert "collection" in str(caught.value.beanie_hint)


def test_the_older_form_by_name_still_loads():
    store = QueryStore.loads(
        json.dumps({"queries": {"paid": {"query": ORDERS_QUERY}}})
    )
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["paid"]
    assert store.get("paid", user=EVERYONE, on=ALL_COLLECTIONS) == ORDERS_QUERY


def test_a_legacy_dict_file_with_a_bad_query_is_refused_whole():
    text = json.dumps(
        {
            "queries": {
                "bad": {"query": {"collection": "orders", "pipeline": 5}}
            }
        }
    )
    with pytest.raises(
        MalformedQueryError, match="pipeline is a list of stages"
    ) as caught:
        QueryStore.loads(text)
    assert caught.value.path == "queries[0]"
    assert '"$match"' in str(caught.value.beanie_hint)


def test_a_good_file_round_trips():
    store = QueryStore()
    store.save("paid", ORDERS_QUERY, "paid orders")
    again = QueryStore.loads(store.dumps())
    assert again.get("paid", user=EVERYONE, on=ALL_COLLECTIONS) == ORDERS_QUERY
    assert (
        again.describe("paid", user=EVERYONE, on=ALL_COLLECTIONS)[
            "description"
        ]
        == "paid orders"
    )


def test_the_names_of_saved_queries_are_sorted():
    store = QueryStore()
    store.save("recent", ORDERS_QUERY)
    store.save("active", ORDERS_QUERY)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == [
        "active",
        "recent",
    ]


def test_a_description_must_be_short_text():
    store = QueryStore()
    exact = "d" * MAX_DESCRIPTION
    store.save("exact_note", ORDERS_QUERY, exact)
    assert (
        store.describe("exact_note", user=EVERYONE, on=ALL_COLLECTIONS)[
            "description"
        ]
        == exact
    )

    with pytest.raises(
        MalformedQueryError, match=f"at most {MAX_DESCRIPTION} characters"
    ) as too_long:
        store.save("long_note", ORDERS_QUERY, "d" * (MAX_DESCRIPTION + 1))
    assert "short note" in str(too_long.value.beanie_hint)

    with pytest.raises(
        MalformedQueryError,
        match=(
            "description of a saved query must be text "
            f"of at most {MAX_DESCRIPTION} characters"
        ),
    ) as not_text:
        store.save("numeric_note", ORDERS_QUERY, 42)
    assert "short note" in str(not_text.value.beanie_hint)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["exact_note"]


async def test_a_refresh_survives_a_row_with_a_list_owner():
    class ListOwnerBacking:
        async def load(self):
            return [
                {"name": "bad", "query": ORDERS_QUERY, "owner": ["ann"]},
                {"name": "good", "query": ORDERS_QUERY, "owner": "ann"},
            ]

    store = QueryStore(backing=ListOwnerBacking())
    await store.refresh(max_age=0)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["good"]
    assert store.skipped == ["bad"]


async def test_saved_queries_that_cannot_be_read_are_skipped_and_named():
    class BadRowBacking:
        async def load(self):
            return [
                {"name": "good", "query": ORDERS_QUERY},
                {"name": "no_query", "description": "nothing"},
                {
                    "name": "malformed",
                    "query": {"collection": "orders", "pipeline": "invalid"},
                },
            ]

        async def save(self, name, item):
            return name

        async def delete(self, ref):
            return None

    store = QueryStore(backing=BadRowBacking())
    await store.refresh()
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["good"]
    assert store.skipped == ["malformed", "no_query"]
