"""Saved queries in the service collection and through server tools: lazy
creation, ownership, policy enforcement, key order preservation, and deletion
by stored document reference (`ref`).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any

import pytest
from bson import ObjectId
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights_patterns import Name
from beanie.exceptions import MalformedQueryError
from beanie.platform.access._policy import Policy
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.access._service import DataService
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

OLD = ObjectId()
BIG: dict[str, Any] = {
    "collection": "orders",
    "pipeline": [{"$match": {"amount": {"$gt": 20}}}],
}
SIMPLE: dict[str, Any] = {"collection": "orders", "pipeline": []}


class Order(Document):
    customer: str = ""
    amount: int = 0

    class Settings:
        name = "orders"


class Secret(Document):
    k: int = 0

    class Settings:
        name = "secrets"


MODELS: dict[str, type[Document]] = {"orders": Order, "secrets": Secret}


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_sq") as db:
        await init_on(db, Order, Secret)
        await db["orders"].insert_many(
            [{"customer": f"c{i}", "amount": 10 * (i + 1)} for i in range(6)]
        )
        yield db


@pytest.fixture
async def old_document() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_sq_ref") as db:
        await db["_beanie_admin_saved_queries"].insert_one(
            {
                "_id": OLD,
                "name": "old",
                "query_json": '{"collection": "orders", "pipeline": []}',
                "owner_id": "u9",
                "owner_name": "anna",
            }
        )
        yield db


def _store_for(db: AsyncDatabase[Any]) -> QueryStore:
    return QueryStore(backing=ServiceBacking(db))


def _box(
    db: AsyncDatabase[Any],
    user: str,
    *,
    admin: bool = False,
    mode: Mode = Mode.READ_ONLY,
) -> Toolbox:
    service = DataService(db, Policy(mode=mode), models=MODELS)
    return Toolbox(
        service, store=_store_for(db), owner_name=user, owner=user, admin=admin
    )


async def _documents(db: AsyncDatabase[Any]) -> list[Any]:
    return [d["_id"] async for d in db["_beanie_admin_saved_queries"].find({})]


# ----------------------------------------------------------- the backing


async def test_nothing_is_written_until_a_query_is_saved(
    shop: AsyncDatabase[Any],
) -> None:
    store = _store_for(shop)
    await store.refresh(max_age=0)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []
    assert (
        "_beanie_admin_saved_queries" not in await shop.list_collection_names()
    )


async def test_a_query_is_kept_as_one_document_with_its_owner(
    shop: AsyncDatabase[Any],
) -> None:
    await _store_for(shop).asave(
        "big", BIG, "big orders", user="ann", on=ALL_COLLECTIONS
    )
    doc = await shop["_beanie_admin_saved_queries"].find_one(
        {"owner_id": "ann", "name": "big"}
    )
    assert doc is not None
    assert "kind" not in doc
    assert doc["owner_id"] == "ann"
    assert doc["description"] == "big orders"
    assert json.loads(doc["query_json"]) == BIG
    assert doc["created"] is not None


async def test_operator_names_in_a_query_are_safe_to_store(
    shop: AsyncDatabase[Any],
) -> None:
    query = {
        "collection": "orders",
        "pipeline": [{"$match": {"$or": [{"amount": {"$gt": 20}}, {"x": 1}]}}],
    }
    await _store_for(shop).asave(
        "tricky", query, user="ann", on=ALL_COLLECTIONS
    )
    other = _store_for(shop)
    await other.refresh(max_age=0)
    assert other.get("tricky", user=EVERYONE, on=ALL_COLLECTIONS) == query


async def test_replacing_keeps_the_creation_time_and_the_owner(
    shop: AsyncDatabase[Any],
) -> None:
    store = _store_for(shop)
    await store.asave("big", BIG, user="ann", on=ALL_COLLECTIONS)
    first = await shop["_beanie_admin_saved_queries"].find_one(
        {"owner_id": "ann", "name": "big"}
    )
    assert first is not None
    await store.asave(
        "big",
        {**BIG, "pipeline": []},
        "changed",
        user="ann",
        on=ALL_COLLECTIONS,
    )
    second = await shop["_beanie_admin_saved_queries"].find_one(
        {"owner_id": "ann", "name": "big"}
    )
    assert second is not None
    assert second["created"] == first["created"]
    assert second["owner_id"] == "ann"
    assert second["description"] == "changed"
    assert await shop["_beanie_admin_saved_queries"].count_documents({}) == 1


async def test_a_damaged_document_is_skipped(
    shop: AsyncDatabase[Any],
) -> None:
    await _store_for(shop).asave("big", BIG, user="ann", on=ALL_COLLECTIONS)
    await shop["_beanie_admin_saved_queries"].insert_one(
        {
            "_id": "saved:junk",
            "v": 2,
            "name": "junk",
            "query_json": "{",
        }
    )
    other = _store_for(shop)
    await other.refresh(max_age=0)
    assert other.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["big"]


# ------------------------------------------------- through the tools of a server


async def test_a_query_saved_by_one_person_is_listed_for_another_instance(
    shop: AsyncDatabase[Any],
) -> None:
    ann = _box(shop, "ann")
    saved = await ann.call("saved", {"action": "save", "name": "big", **BIG})
    assert saved["ok"] is True
    again = _box(shop, "ann")
    listed = await again.call("saved", {"action": "list"})
    assert [q["name"] for q in listed["queries"]] == ["big"]
    assert "owner" not in listed["queries"][0]


async def test_another_instance_runs_it_under_its_own_policy(
    shop: AsyncDatabase[Any],
) -> None:
    await _box(shop, "ann").call(
        "saved", {"action": "save", "name": "big", **BIG}
    )
    service = DataService(
        shop,
        Policy(mode=Mode.READ_ONLY, collections_deny=(Name("orders"),)),
        models=MODELS,
    )
    denied = Toolbox(
        service, store=_store_for(shop), owner_name="ann", owner="ann"
    )
    result = await denied.call("query", {"saved": "big"})
    assert result["ok"] is False
    assert result == {
        "ok": False,
        "error": "no saved query 'big'",
        "hint": "Saved queries: none.",
    }
    allowed = await _box(shop, "ann").call("query", {"saved": "big"})
    assert allowed["ok"] is True
    assert allowed["count"] == 4


async def test_only_the_owner_or_an_administrator_changes_a_saved_query(
    shop: AsyncDatabase[Any],
) -> None:
    await _box(shop, "ann").call(
        "saved", {"action": "save", "name": "big", **BIG}
    )
    bob = _box(shop, "bob")
    mine = await bob.call(
        "saved", {"action": "save", "name": "big", "collection": "orders"}
    )
    assert mine["ok"] is True
    assert (
        await shop["_beanie_admin_saved_queries"].count_documents(
            {"name": "big"}
        )
        == 2
    )
    deleted = await bob.call("saved", {"action": "delete", "name": "big"})
    assert deleted["ok"] is True
    again = await bob.call("saved", {"action": "delete", "name": "big"})
    assert again["ok"] is False
    assert "ann" not in again["error"]
    boss = _box(shop, "boss", admin=True)
    gone = await boss.call("saved", {"action": "delete", "name": "big"})
    assert gone["ok"] is True
    assert await shop["_beanie_admin_saved_queries"].count_documents({}) == 0


async def test_a_query_saved_by_the_saved_tool_goes_to_the_database_too(
    shop: AsyncDatabase[Any],
) -> None:
    result = await _box(shop, "ann").call(
        "saved", {"action": "save", "name": "kept", **BIG}
    )
    assert result["ok"] is True
    doc = await shop["_beanie_admin_saved_queries"].find_one(
        {"owner_id": "ann", "name": "kept"}
    )
    assert doc is not None
    assert doc["owner_id"] == "ann"


async def test_a_deleted_query_disappears_for_other_instances(
    shop: AsyncDatabase[Any],
) -> None:
    ann, bob = _box(shop, "ann"), _box(shop, "ann")
    await ann.call("saved", {"action": "save", "name": "big", **BIG})
    assert (await bob.call("saved", {"action": "list"}))["queries"]
    await ann.call("saved", {"action": "delete", "name": "big"})
    await bob.store.refresh(max_age=0)
    assert (await bob.call("saved", {"action": "list"}))["queries"] == []


async def test_the_local_mode_keeps_saved_queries_in_memory_only(
    shop: AsyncDatabase[Any],
) -> None:
    local = Toolbox(
        DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS)
    )
    await local.call("saved", {"action": "save", "name": "big", **BIG})
    assert (
        "_beanie_admin_saved_queries" not in await shop.list_collection_names()
    )
    assert (await local.call("saved", {"action": "list"}))["queries"][0][
        "name"
    ] == "big"


async def test_the_database_keeps_one_document_for_each_owner_and_name(
    shop: AsyncDatabase[Any],
) -> None:
    backing = ServiceBacking(shop)
    item = {"query": BIG, "description": None, "owner": "ann"}
    ref = await backing.save("big", item)
    await backing.save("big", {**item, "description": "again"})
    await backing.save("big", {**item, "owner": "bob"})
    docs = await shop["_beanie_admin_saved_queries"].find({}).to_list()
    assert sorted((d["owner_id"], d["description"]) for d in docs) == [
        ("ann", "again"),
        ("bob", None),
    ]
    [first] = [d for d in docs if d["owner_id"] == "ann"]
    assert ref == str(first["_id"])
    await backing.delete(ref)
    assert await shop["_beanie_admin_saved_queries"].count_documents({}) == 1


# ----------------------------------------- private queries, key order


async def test_the_key_order_of_a_saved_sort_survives_the_database(
    shop: AsyncDatabase[Any],
) -> None:
    sort = {"collection": "orders", "pipeline": [{"$sort": {"b": -1, "a": 1}}]}
    await _box(shop, "ann").call(
        "saved", {"action": "save", "name": "s", **sort}
    )
    fresh = _store_for(shop)
    await fresh.refresh(max_age=0)
    assert list(
        fresh.get("s", user=EVERYONE, on=ALL_COLLECTIONS)["pipeline"][0][
            "$sort"
        ]
    ) == [
        "b",
        "a",
    ]


async def test_a_query_is_visible_only_to_its_owner_through_the_tools(
    shop: AsyncDatabase[Any],
) -> None:
    await _box(shop, "ann").call(
        "saved", {"action": "save", "name": "big", **BIG}
    )
    bob = _box(shop, "bob")
    listed = await bob.call("saved", {"action": "list"})
    assert listed["queries"] == []
    shown = await bob.call("saved", {"action": "show", "name": "big"})
    assert shown["ok"] is False
    assert "no saved query" in shown["error"].lower()
    assert "ann" not in shown["error"]
    ran = await bob.call("query", {"saved": "big"})
    assert ran["ok"] is False
    assert "no saved query" in ran["error"].lower()
    assert "ann" not in ran["error"]
    mine = await _box(shop, "ann").call("saved", {"action": "list"})
    assert [q["name"] for q in mine["queries"]] == ["big"]
    boss = await _box(shop, "boss", admin=True).call(
        "saved", {"action": "list"}
    )
    assert [q["name"] for q in boss["queries"]] == ["big"]


async def test_the_database_summary_lists_only_visible_queries(
    shop: AsyncDatabase[Any],
) -> None:
    await _box(shop, "ann").call(
        "saved", {"action": "save", "name": "big", **BIG}
    )
    summary = await _box(shop, "bob").call("describe", {"topic": "database"})
    assert summary["saved"] == []
    summary = await _box(shop, "ann").call("describe", {"topic": "database"})
    assert summary["saved"] == ["big"]


async def test_a_query_on_a_closed_collection_is_not_shown(
    shop: AsyncDatabase[Any],
) -> None:
    await shop["secrets"].insert_one({"k": 1})
    wide = DataService(shop, Policy(mode=Mode.READ_ONLY), models=MODELS)
    store = _store_for(shop)
    owner = Toolbox(wide, store=store, owner_name="ann", owner="ann")
    await owner.call(
        "saved", {"action": "save", "name": "s", "collection": "secrets"}
    )
    narrow = DataService(
        shop,
        Policy(mode=Mode.READ_ONLY, collections_allow=(Name("orders"),)),
        models=MODELS,
    )
    reader = Toolbox(
        narrow, store=_store_for(shop), owner_name="ann", owner="ann"
    )
    listed = await reader.call("saved", {"action": "list"})
    assert listed["queries"] == []
    shown = await reader.call("saved", {"action": "show", "name": "s"})
    assert shown["ok"] is False
    assert "secrets" not in json.dumps(shown)


# --------------------------------------------------- delete by stored ref


async def test_load_hands_out_the_stored_id_as_ref(
    old_document: AsyncDatabase[Any],
) -> None:
    rows = await ServiceBacking(old_document).load()
    assert [r["ref"] for r in rows] == [str(OLD)]


async def test_an_administrator_deletes_a_query_of_a_lost_owner(
    old_document: AsyncDatabase[Any],
) -> None:
    store = QueryStore(backing=ServiceBacking(old_document))
    await store.adelete("old", user="boss", admin=True, on=ALL_COLLECTIONS)
    assert await _documents(old_document) == []
    await store.refresh(max_age=0)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


async def test_a_new_query_is_deleted_by_its_own_id(
    old_document: AsyncDatabase[Any],
) -> None:
    store = QueryStore(backing=ServiceBacking(old_document))
    await store.asave("mine", SIMPLE, user="u1", on=ALL_COLLECTIONS)
    assert len(await _documents(old_document)) == 2
    await store.adelete("mine", user="u1", on=ALL_COLLECTIONS)
    assert await _documents(old_document) == [OLD]


async def test_a_delete_of_a_stored_id_nobody_has_is_no_error(
    old_document: AsyncDatabase[Any],
) -> None:
    backing = ServiceBacking(old_document)
    await backing.delete(str(OLD))
    await backing.delete(str(OLD))
    assert await _documents(old_document) == []


def test_the_ref_is_not_written_by_dumps() -> None:
    store = QueryStore.loads(
        '{"queries": [{"name": "a", "query": {"collection": "o", '
        '"pipeline": []}, "ref": "saved:a"}]}'
    )
    assert "ref" not in store.dumps()


async def test_the_store_passes_the_ref_to_the_backing() -> None:
    asked: list[str] = []
    held: dict[str, dict[str, Any]] = {
        "a": {"name": "a", "query": SIMPLE, "owner": "x", "ref": "doc-7"}
    }

    class _RecordingBacking:
        async def load(self) -> list[dict[str, Any]]:
            return list(held.values())

        async def save(self, name: str, item: Mapping[str, Any]) -> str:
            held[name] = {"name": name, **item, "ref": f"new-{name}"}
            return f"new-{name}"

        async def delete(self, ref: str) -> None:
            asked.append(ref)

    store = QueryStore(backing=_RecordingBacking())
    await store.adelete("a", user="boss", admin=True, on=ALL_COLLECTIONS)
    assert asked == ["doc-7"]
    await store.asave("b", SIMPLE, user="u", on=ALL_COLLECTIONS)
    await store.adelete("b", user="u", on=ALL_COLLECTIONS)
    assert asked == ["doc-7", "new-b"]


async def test_a_document_without_a_name_does_not_break_the_read(
    old_document: AsyncDatabase[Any],
) -> None:
    await old_document["_beanie_admin_saved_queries"].insert_many(
        [
            {"_id": "saved:noname", "query_json": "{}"},
            {
                "_id": "saved:badname",
                "name": 5,
                "query_json": "{}",
            },
        ]
    )
    store = QueryStore(backing=ServiceBacking(old_document))
    await store.refresh(max_age=0)
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["old"]
    assert store.last_error is None


async def test_a_backing_that_gives_no_ref_makes_a_delete_an_error() -> None:
    class _MissingRefBacking:
        async def load(self) -> list[dict[str, Any]]:
            return [{"name": "a", "query": SIMPLE, "owner": "x"}]

        async def save(self, name: str, item: Mapping[str, Any]) -> str:
            return name

        async def delete(self, ref: str) -> None:
            raise AssertionError("must not be asked without a ref")

    store = QueryStore(backing=_MissingRefBacking())
    with pytest.raises(MalformedQueryError) as caught:
        await store.adelete("a", user="boss", admin=True, on=ALL_COLLECTIONS)
    assert caught.value.beanie_hint
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["a"]
