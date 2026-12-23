"""Addressing rules for saved queries: explicit address for unowned queries,
owner id precedence over owner name, bounded error text and hints, and type
checking on query names and addresses."""

from collections.abc import Mapping
from typing import Any

import pytest

from beanie.exceptions import BeanieError, MalformedQueryError
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    MAX_ADDRESS,
    MAX_HINT_NAMES,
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
ADMIN: dict[str, Any] = {"user": "boss", "admin": True, "on": ALL_COLLECTIONS}


class DictBacking:
    """In-memory backing keyed by (owner, name) for address lookup tests."""

    def __init__(self) -> None:
        self.items: dict[tuple[str | None, str], dict[str, Any]] = {}

    async def load(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "ref": f"{owner}:{name}", **item}
            for (owner, name), item in self.items.items()
        ]

    async def save(self, name: str, item: Mapping[str, Any]) -> str:
        self.items[item["owner"], name] = dict(item)
        return f"{item['owner']}:{name}"

    async def delete(self, ref: str) -> None:
        for key in list(self.items):
            if f"{key[0]}:{key[1]}" == ref:
                del self.items[key]

    def put(
        self,
        owner: str | None,
        name: str,
        query: Mapping[str, Any],
        owner_name: str | None = None,
    ) -> None:
        self.items[owner, name] = {
            "query": query,
            "description": None,
            "owner": owner,
            "owner_name": owner_name,
            "orphan": False,
        }


async def loaded(backing: DictBacking) -> QueryStore:
    store = QueryStore(backing=backing)
    await store.refresh(max_age=0)
    return store


# ------------------------------------------------ unowned query addressing


async def test_a_query_with_no_owner_has_the_address_dash_slash_name() -> None:
    backing = DictBacking()
    backing.put(None, "allo", BIG_ORDERS)
    backing.put("ann_id", "allo", PRO_ORDERS, owner_name="ann")
    store = await loaded(backing)
    assert store.names(**ADMIN) == ["-/allo", "ann_id/allo"]
    assert store.get("-/allo", **ADMIN) == BIG_ORDERS


async def test_every_address_that_entries_prints_is_found_by_get_describe_and_delete() -> (
    None
):
    backing = DictBacking()
    backing.put(None, "allo", BIG_ORDERS)
    backing.put("ann_id", "allo", PRO_ORDERS, owner_name="ann")
    backing.put("bob_id", "solo", BIG_ORDERS, owner_name="bob")
    store = await loaded(backing)
    expected = {
        "-/allo": BIG_ORDERS,
        "ann_id/allo": PRO_ORDERS,
        "solo": BIG_ORDERS,
    }
    for row in store.entries(**ADMIN):
        described = store.describe(row["address"], **ADMIN)
        assert described["name"] == row["name"]
        assert store.get(row["address"], **ADMIN) == described["query"]
        assert store.get(row["address"], **ADMIN) == expected[row["address"]]
    for row in store.entries(**ADMIN):
        await store.adelete(row["address"], **ADMIN)
    assert store.names(**ADMIN) == []
    assert backing.items == {}


async def test_the_hint_of_a_shared_name_names_addresses_that_work() -> None:
    backing = DictBacking()
    backing.put(None, "allo", BIG_ORDERS)
    backing.put("ann_id", "allo", PRO_ORDERS, owner_name="ann")
    store = await loaded(backing)
    with pytest.raises(
        MalformedQueryError, match="several saved queries"
    ) as caught:
        store.get("allo", **ADMIN)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert "-/allo" in hint
    assert "ann_id/allo" in hint
    assert "None" not in hint


async def test_a_call_without_a_person_sees_all_and_is_told_to_say_which() -> (
    None
):
    backing = DictBacking()
    backing.put(None, "allo", BIG_ORDERS)
    backing.put("ann_id", "allo", PRO_ORDERS, owner_name="ann")
    store = await loaded(backing)
    with pytest.raises(
        MalformedQueryError, match="several saved queries"
    ) as caught:
        store.get("allo", user=EVERYONE, on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    assert "-/allo" in caught.value.beanie_hint
    assert "ann_id/allo" in caught.value.beanie_hint
    assert store.get("-/allo", user=EVERYONE, on=ALL_COLLECTIONS) == BIG_ORDERS


async def test_a_person_still_reaches_the_shared_query_by_its_bare_name() -> (
    None
):
    backing = DictBacking()
    backing.put(None, "allo", BIG_ORDERS)
    store = await loaded(backing)
    assert (
        store.get("allo", user="reader_id", on=ALL_COLLECTIONS) == BIG_ORDERS
    )


# ----------------------------------------- owner id before owner name


async def test_an_address_that_matches_an_owner_id_does_not_match_a_name() -> (
    None
):
    backing = DictBacking()
    backing.put("owner_one", "daily", BIG_ORDERS, owner_name="owner_two")
    backing.put("owner_two", "daily", PRO_ORDERS, owner_name="bob")
    store = await loaded(backing)
    assert store.get("owner_two/daily", **ADMIN) == PRO_ORDERS
    assert store.get("owner_one/daily", **ADMIN) == BIG_ORDERS
    assert store.get("bob/daily", **ADMIN) == PRO_ORDERS


async def test_the_owner_name_is_used_when_no_owner_has_that_id() -> None:
    backing = DictBacking()
    backing.put("owner_one", "daily", BIG_ORDERS, owner_name="ann")
    store = await loaded(backing)
    assert store.get("ann/daily", **ADMIN) == BIG_ORDERS


# ------------------------------------------------ bounded error text and hints


async def test_a_long_address_is_refused_with_a_short_text_and_no_echo() -> (
    None
):
    store = await loaded(DictBacking())
    with pytest.raises(
        MalformedQueryError, match="not the address of a saved query"
    ) as caught:
        store.get("x" * 100_000, user=EVERYONE, on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    assert len(str(caught.value)) < 300
    assert len(caught.value.beanie_hint) < 300
    assert "xxxxxxxxxx" not in str(caught.value)


async def test_an_address_that_is_not_shaped_like_a_name_is_refused_short() -> (
    None
):
    store = await loaded(DictBacking())
    for address in (
        "first second",
        "<script>",
        "",
        "one/two/three four",
        "x" * 65,
    ):
        with pytest.raises(
            MalformedQueryError, match="not the address of a saved query"
        ) as caught:
            store.get(address, user=EVERYONE, on=ALL_COLLECTIONS)
        assert len(str(caught.value)) < 300, address
        assert caught.value.beanie_hint is not None
        assert "1 to 64" in caught.value.beanie_hint


async def test_the_hint_lists_a_few_names_and_counts_the_rest() -> None:
    backing = DictBacking()
    for number in range(10_000):
        backing.put("ann_id", f"report_{number}", BIG_ORDERS)
    store = await loaded(backing)
    with pytest.raises(
        MalformedQueryError, match="no saved query 'nothing'"
    ) as caught:
        store.get("nothing", user=EVERYONE, on=ALL_COLLECTIONS)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert len(hint) < 1_000
    assert "more" in hint
    assert len(str(caught.value)) < 300


async def test_the_hint_of_a_few_names_lists_them_all() -> None:
    backing = DictBacking()
    backing.put("ann_id", "alpha", BIG_ORDERS)
    backing.put("ann_id", "beta", BIG_ORDERS)
    store = await loaded(backing)
    with pytest.raises(
        MalformedQueryError, match="no saved query 'nothing'"
    ) as caught:
        store.get("nothing", user=EVERYONE, on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint == "Saved queries: alpha, beta."


# ---------------------------------------- non-text name and address checks


@pytest.mark.parametrize("wrong", [5, None, b"bytes", ["list"], 1.5])
def test_a_name_that_is_not_text_is_a_beanie_error_with_a_hint(
    wrong: Any,
) -> None:
    store = QueryStore()
    store.save("valid_name", BIG_ORDERS)
    for call in (
        lambda: store.save(wrong, BIG_ORDERS),
        lambda: store.get(wrong, user=EVERYONE, on=ALL_COLLECTIONS),
        lambda: store.describe(wrong, user=EVERYONE, on=ALL_COLLECTIONS),
        lambda: store.delete(wrong),
    ):
        with pytest.raises(
            MalformedQueryError,
            match=f"must be text, got {type(wrong).__name__}",
        ) as caught:
            call()
        assert isinstance(caught.value, BeanieError)
        assert caught.value.beanie_hint is not None
        assert "paid_orders" in caught.value.beanie_hint


@pytest.mark.parametrize("wrong", [5, None])
async def test_the_async_writes_refuse_a_name_that_is_not_text(
    wrong: Any,
) -> None:
    store = await loaded(DictBacking())
    with pytest.raises(
        MalformedQueryError, match=f"must be text, got {type(wrong).__name__}"
    ) as caught:
        await store.asave(wrong, BIG_ORDERS, user="ann_id", on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    assert "paid_orders" in caught.value.beanie_hint
    with pytest.raises(
        MalformedQueryError, match=f"must be text, got {type(wrong).__name__}"
    ) as caught:
        await store.adelete(wrong, user="ann_id", on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    assert "paid_orders" in caught.value.beanie_hint


# ------------------------------------------------------- address length bounds


async def test_an_address_over_the_limit_is_refused_even_when_its_name_is_fine() -> (
    None
):
    store = await loaded(DictBacking())
    address = "o" * (MAX_ADDRESS - 4) + "/paid"
    assert len(address) == MAX_ADDRESS + 1
    with pytest.raises(
        MalformedQueryError, match="not the address of a saved query"
    ) as caught:
        store.get(address, user=EVERYONE, on=ALL_COLLECTIONS)
    assert len(str(caught.value)) < 300
    assert "oooooooooo" not in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "1 to 64" in caught.value.beanie_hint


async def test_an_address_at_the_limit_is_looked_up_and_its_error_stays_short() -> (
    None
):
    store = await loaded(DictBacking())
    address = "o" * (MAX_ADDRESS - 5) + "/paid"
    assert len(address) == MAX_ADDRESS
    with pytest.raises(MalformedQueryError) as caught:
        store.get(address, user=EVERYONE, on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint is not None
    assert str(caught.value).startswith("no saved query")
    assert len(str(caught.value)) + len(caught.value.beanie_hint) < 400


def test_a_huge_bad_name_in_save_gives_a_short_text() -> None:
    store = QueryStore()
    with pytest.raises(
        MalformedQueryError, match="not a usable name"
    ) as caught:
        store.save("x" * 100_000 + " ", BIG_ORDERS)
    assert len(str(caught.value)) < 300
    assert "x" * 71 not in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "1 to 64" in caught.value.beanie_hint


async def test_the_hint_of_a_name_with_many_owners_is_bounded() -> None:
    backing = DictBacking()
    total = MAX_HINT_NAMES + 7
    for number in range(total):
        backing.put(
            f"owner_{number:03d}",
            "allo",
            BIG_ORDERS,
            owner_name=f"person_{number:03d}",
        )
    store = await loaded(backing)
    with pytest.raises(
        MalformedQueryError, match="several saved queries"
    ) as caught:
        store.get("allo", **ADMIN)
    hint = caught.value.beanie_hint
    assert hint is not None
    assert hint.count("/allo") == MAX_HINT_NAMES
    assert "and 7 more" in hint
