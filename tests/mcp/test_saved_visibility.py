"""Feature tests: the `saved` actions agree on which queries exist; no text names a query on a closed collection."""

import json
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)
from tests.support.database import init_on, scratch_database
from tests.support.mcp import MODEL_NOTE
from tests.support.mcp import LocalAssistant as _LocalAssistant

pytestmark = pytest.mark.feature


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


class CustomersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


MODELS: tuple[type[Document], ...] = (
    OrdersRow,
    CustomersRow,
)


class LocalAssistant(_LocalAssistant):
    """The assistant of these tests: it serves the models above unless it is
    given others."""

    def __init__(
        self,
        db: AsyncDatabase[Any],
        *grant: Any,
        models: Sequence[type[Document]] = MODELS,
        **options: Any,
    ) -> None:
        super().__init__(db, *grant, models=models, **options)


READ = "orders:view,query"
ON_ORDERS: dict[str, Any] = {"collection": "orders", "pipeline": []}
ON_CUSTOMERS: dict[str, Any] = {"collection": "customers", "pipeline": []}


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("mcp_saved_visibility") as db:
        await init_on(db, *MODELS, skip_indexes=True)
        await db["orders"].insert_many([{"number": i} for i in range(3)])
        await db["customers"].insert_many([{"name": "ann"}])
        yield db


def _reader(db: AsyncDatabase[Any], store: QueryStore) -> LocalAssistant:
    return LocalAssistant(db, READ, store=store, owner="rob")


SOURCES = pytest.mark.parametrize(
    "form",
    [
        lambda name: {"collection": name, "pipeline": []},
        lambda name: {
            "recipe": "sample_docs",
            "args": {"collection": name},
        },
        lambda name: {"code": f'frame("{name}")'},
    ],
    ids=["collection", "recipe", "code"],
)


@SOURCES
async def test_saving_on_a_misspelled_collection_is_refused(
    shop: AsyncDatabase[Any], form: Callable[[str], dict[str, Any]]
) -> None:
    assistant = LocalAssistant(shop, READ)
    answer = await assistant.call(
        "saved", {"action": "save", "name": "typo", **form("ordrs")}
    )
    assert answer == {
        "ok": False,
        "error": "there is no collection 'ordrs'; did you mean 'orders'?",
        "hint": "Collections: orders" + MODEL_NOTE,
    }
    listed = await assistant.call("saved", {"action": "list"})
    assert listed["queries"] == []


@SOURCES
async def test_saving_on_a_collection_the_reader_cannot_see_looks_the_same(
    shop: AsyncDatabase[Any], form: Callable[[str], dict[str, Any]]
) -> None:
    assistant = LocalAssistant(shop, READ)
    hidden = await assistant.call(
        "saved", {"action": "save", "name": "spy", **form("customers")}
    )
    assert hidden == {
        "ok": False,
        "error": "there is no collection 'customers'",
        "hint": "Collections: orders" + MODEL_NOTE,
    }


NO_SUCH_QUERY = {
    "ok": False,
    "error": "no saved query 'old'",
    "hint": "Saved queries: none.",
}


async def test_a_query_on_a_closed_collection_is_answered_as_an_unknown_name(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    store.save("old", ON_CUSTOMERS, "kept before the collection was closed")
    box = _reader(shop, store)
    show = await box.call("saved", {"action": "show", "name": "old"})
    delete = await box.call("saved", {"action": "delete", "name": "old"})
    assert show == NO_SUCH_QUERY
    assert delete == NO_SUCH_QUERY
    unknown = await box.call("saved", {"action": "show", "name": "older"})
    assert unknown["error"] == "no saved query 'older'"
    assert unknown["hint"] == "Saved queries: none."
    assert store.names(user="rob", on=ALL_COLLECTIONS) == ["old"]


@pytest.mark.parametrize("plan_only", [False, True], ids=["run", "plan"])
async def test_running_a_query_on_a_closed_collection_looks_like_no_query(
    shop: AsyncDatabase[Any], plan_only: bool
) -> None:
    store = QueryStore()
    store.save("old", ON_CUSTOMERS, "kept before the collection was closed")
    box = _reader(shop, store)
    answer = await box.call("query", {"saved": "old", "plan_only": plan_only})
    assert answer == NO_SUCH_QUERY


async def test_no_text_names_a_saved_query_on_a_closed_collection(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    store.save("payroll_report", ON_CUSTOMERS, "hidden")
    store.save("recent", ON_ORDERS, "visible")
    box = _reader(shop, store)
    unknown = await box.call("saved", {"action": "show", "name": "nope"})
    near = await box.call(
        "saved", {"action": "show", "name": "payroll_reports"}
    )
    assert unknown == {
        "ok": False,
        "error": "no saved query 'nope'",
        "hint": "Saved queries: recent.",
    }
    assert near == {
        "ok": False,
        "error": "no saved query 'payroll_reports'",
        "hint": "Saved queries: recent.",
    }


async def test_a_reader_sees_a_name_once_and_the_own_query_wins(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    store.save("allo", ON_ORDERS, "shared by nobody")
    await store.asave(
        "allo",
        ON_ORDERS,
        "mine",
        user="rob",
        owner_name="rob",
        on=ALL_COLLECTIONS,
    )
    box = _reader(shop, store)
    listed = await box.call("saved", {"action": "list"})
    assert listed["queries"] == [
        {"name": "allo", "description": "mine", "collection": "orders"}
    ]
    database = await box.call("describe", {})
    assert database["saved"] == ["allo"]


JOINED: dict[str, Any] = {
    "collection": "orders",
    "pipeline": [
        {
            "$lookup": {
                "from": "customers",
                "localField": "customer",
                "foreignField": "_id",
                "as": "who",
            }
        }
    ],
}


async def test_a_query_that_joins_a_closed_collection_is_not_seen(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    store.save("joined", JOINED, "reads customers inside its pipeline")
    store.save("plain", ON_ORDERS, "reads orders only")
    box = _reader(shop, store)
    listed = await box.call("saved", {"action": "list"})
    described = await box.call("describe", {})
    assert [q["name"] for q in listed["queries"]] == ["plain"]
    assert described["saved"] == ["plain"]
    expected = {
        "ok": False,
        "error": "no saved query 'joined'",
        "hint": "Saved queries: plain.",
    }
    for call in (
        ("saved", {"action": "show", "name": "joined"}),
        ("saved", {"action": "delete", "name": "joined"}),
        ("query", {"saved": "joined"}),
        ("query", {"saved": "joined", "plan_only": True}),
    ):
        assert await box.call(*call) == expected, call
    assert store.names(user="rob", on=ALL_COLLECTIONS) == ["joined", "plain"]


async def test_a_name_held_by_a_query_on_a_closed_collection_cannot_be_reused(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    await store.asave(
        "old",
        ON_CUSTOMERS,
        "mine, from before",
        user="rob",
        owner_name="rob",
        on=ALL_COLLECTIONS,
    )
    box = _reader(shop, store)
    answer = await box.call(
        "saved", {"action": "save", "name": "old", **ON_ORDERS}
    )
    assert answer == {
        "ok": False,
        "error": "the name 'old' cannot be used",
        "hint": "Choose another name for the saved query.",
    }
    kept = store.get("old", user="rob", on=ALL_COLLECTIONS)
    assert kept["collection"] == "customers"


@pytest.mark.parametrize("method", ["entries", "names", "get", "describe"])
def test_a_store_read_without_the_collections_is_refused(method: str) -> None:
    store = QueryStore()
    read: Callable[..., Any] = getattr(store, method)
    arguments = () if method in ("entries", "names") else ("any",)
    with pytest.raises(TypeError, match="'on'"):
        read(*arguments, user="rob")


WRITES = pytest.mark.parametrize(
    "stage",
    [{"$out": "customers"}, {"$merge": {"into": "customers"}}],
    ids=["out", "merge"],
)
WRITE_REFUSED = {
    "ok": False,
    "error": "queries only read; a query that writes ($out, $merge) is neither run nor saved",
    "hint": "Use the reading part; change documents with the change tool or on their own page.",
}


def _shared_with(name: str, query: dict[str, Any]) -> QueryStore:
    """A store that holds a query nobody checked when it was kept (a row of the database)."""
    row = {"name": name, "query": query, "description": "copies orders"}
    other = {"name": "plain", "query": ON_ORDERS, "description": "reads"}
    return QueryStore.loads(json.dumps({"queries": [row, other]}))


@WRITES
async def test_a_query_that_writes_a_closed_collection_is_not_seen(
    shop: AsyncDatabase[Any], stage: dict[str, Any]
) -> None:
    store = _shared_with("copy", {"collection": "orders", "pipeline": [stage]})
    box = _reader(shop, store)
    listed = await box.call("saved", {"action": "list"})
    described = await box.call("describe", {})
    assert [q["name"] for q in listed["queries"]] == ["plain"]
    assert described["saved"] == ["plain"]
    expected = {
        "ok": False,
        "error": "no saved query 'copy'",
        "hint": "Saved queries: plain.",
    }
    for call in (
        ("saved", {"action": "show", "name": "copy"}),
        ("saved", {"action": "delete", "name": "copy"}),
        ("query", {"saved": "copy"}),
        ("query", {"saved": "copy", "plan_only": True}),
    ):
        assert await box.call(*call) == expected, call
    assert store.names(user="rob", on=ALL_COLLECTIONS) == ["copy", "plain"]


@WRITES
async def test_saving_a_query_that_writes_is_refused(
    shop: AsyncDatabase[Any], stage: dict[str, Any]
) -> None:
    store = QueryStore()
    box = _reader(shop, store)
    answer = await box.call(
        "saved",
        {
            "action": "save",
            "name": "copy",
            "collection": "orders",
            "pipeline": [stage],
        },
    )
    assert answer == WRITE_REFUSED
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []


async def test_saving_a_query_that_joins_a_closed_collection_is_refused(
    shop: AsyncDatabase[Any],
) -> None:
    store = QueryStore()
    box = _reader(shop, store)
    answer = await box.call(
        "saved", {"action": "save", "name": "joined", **JOINED}
    )
    assert answer == {
        "ok": False,
        "error": "there is no collection 'customers'",
        "hint": "Collections: orders" + MODEL_NOTE,
    }
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == []
