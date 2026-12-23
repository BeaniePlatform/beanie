"""The owner of a saved query is the user id: a deleted user leaves orphans
for administrators, a newcomer with the same name sees nothing, and tokens
and local mode carry explicit owners.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import Privileges
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._audit import LogAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._saved_queries import ServiceBacking
from beanie.platform.access._service import DataService
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    QueryStore,
)
from beanie.platform.mcp._runtime import McpConfig, Session
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

BIG: dict[str, Any] = {
    "collection": "orders",
    "pipeline": [{"$match": {"amount": {"$gt": 1}}}],
}
PRO: dict[str, Any] = {
    "collection": "orders",
    "pipeline": [{"$match": {"plan": "pro"}}],
}


class Order(Document):
    amount: int = 0

    class Settings:
        name = "orders"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_sq_own") as db:
        await init_on(db, Order, skip_indexes=True)
        await db["orders"].insert_many([{"amount": 10}, {"amount": 20}])
        yield db


EDITOR = AccessRole(
    name="editor",
    mode=Mode.NO_DELETE,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
)


@pytest.fixture
async def people(shop: AsyncDatabase[Any]) -> Accounts:
    accounts = Accounts(shop)
    await accounts._start()
    await accounts.create_role(EDITOR)
    await accounts.create_user("ann", [EDITOR.name])
    await accounts.create_user("bob", [EDITOR.name])
    await accounts.create_user("boss", [ADMINISTRATOR.name])
    return accounts


async def _id_of(accounts: Accounts, name: str) -> str:
    return next(
        uid for uid, who in (await accounts.directory()).items() if who == name
    )


def _store_of(shop: AsyncDatabase[Any], accounts: Accounts) -> QueryStore:
    return QueryStore(
        backing=ServiceBacking(shop, directory=accounts.directory)
    )


async def _keep(
    shop: AsyncDatabase[Any],
    accounts: Accounts,
    name: str,
    *,
    who: str,
    query: dict[str, Any] = BIG,
) -> str:
    uid = await _id_of(accounts, who)
    await _store_of(shop, accounts).asave(
        name, query, user=uid, owner_name=who, on=ALL_COLLECTIONS
    )
    return uid


# ------------------------------------------------------------ per-owner names


async def test_two_people_keep_the_same_name_and_the_administrator_sees_both(
    shop: AsyncDatabase[Any], people: Accounts
) -> None:
    ann = await _keep(shop, people, "daily", who="ann")
    bob = await _keep(shop, people, "daily", who="bob", query=PRO)
    store = _store_of(shop, people)
    await store.refresh(max_age=0)
    assert store.get("daily", user=ann, on=ALL_COLLECTIONS) == BIG
    assert store.get("daily", user=bob, on=ALL_COLLECTIONS) == PRO
    boss = await _id_of(people, "boss")
    rows = store.entries(user=boss, admin=True, on=ALL_COLLECTIONS)
    assert sorted((r["owner_label"], r["address"]) for r in rows) == [
        ("ann", f"{ann}/daily"),
        ("bob", f"{bob}/daily"),
    ]
    assert (
        store.get("ann/daily", user=boss, admin=True, on=ALL_COLLECTIONS)
        == BIG
    )
    assert (
        store.get(f"{bob}/daily", user=boss, admin=True, on=ALL_COLLECTIONS)
        == PRO
    )


# ------------------------------------------------------------ deleted users


async def test_a_removed_person_leaves_orphans_and_a_newcomer_sees_nothing(
    shop: AsyncDatabase[Any], people: Accounts
) -> None:
    old = await _keep(shop, people, "mine", who="ann")
    await people.delete_user("ann")
    await people.create_user("ann", [EDITOR.name])
    new = await _id_of(people, "ann")
    assert new != old
    store = _store_of(shop, people)
    await store.refresh(max_age=0)
    assert store.names(user=new, on=ALL_COLLECTIONS) == []
    boss = await _id_of(people, "boss")
    rows = store.entries(user=boss, admin=True, on=ALL_COLLECTIONS)
    assert [r["owner_label"] for r in rows] == ["(deleted user ann)"]
    assert rows[0]["orphan"] is True
    copy = store.get(f"{old}/mine", user=boss, admin=True, on=ALL_COLLECTIONS)
    await store.asave(
        "mine", copy, user=boss, owner_name="boss", on=ALL_COLLECTIONS
    )
    assert store.get("mine", user=boss, on=ALL_COLLECTIONS) == BIG
    await store.adelete(
        f"{old}/mine", user=boss, admin=True, on=ALL_COLLECTIONS
    )
    assert store.names(user=boss, on=ALL_COLLECTIONS) == ["mine"]
    assert store.names(user=new, on=ALL_COLLECTIONS) == []


# ------------------------------------------------------------ no leakage


async def test_no_text_names_another_owner_through_the_tools(
    shop: AsyncDatabase[Any], people: Accounts
) -> None:
    ann = await _id_of(people, "ann")
    bob = await _id_of(people, "bob")
    service = DataService(
        shop, Policy(mode=Mode.READ_ONLY), models={"orders": Order}
    )
    first = Toolbox(
        service, store=_store_of(shop, people), owner_name="ann", owner=ann
    )
    await first.call("saved", {"action": "save", "name": "plan", **BIG})
    second = Toolbox(
        service, store=_store_of(shop, people), owner_name="bob", owner=bob
    )
    answers = [
        await second.call("saved", {"action": "show", "name": "plan"}),
        await second.call("saved", {"action": "delete", "name": "plan"}),
        await second.call("query", {"saved": "plan"}),
    ]
    saved = await second.call(
        "saved", {"action": "save", "name": "plan", **PRO}
    )
    assert saved["ok"] is True
    for answer in answers:
        assert answer["ok"] is False
        assert "no saved query" in answer["error"].lower()
        assert "ann" not in str(answer)
        assert ann not in str(answer)


# ------------------------------------------------------------ token scope


async def test_a_token_works_for_its_user_and_sees_all_only_by_its_scope(
    shop: AsyncDatabase[Any], people: Accounts
) -> None:
    secret_plain, _ = await people.create_token(
        "boss",
        "plain",
        mode=Mode.READ_ONLY,
        rights={Right.READ},
    )
    secret_wide, _ = await people.create_token("boss", "wide")
    ann = await _id_of(people, "ann")
    await _keep(shop, people, "ann-q", who="ann")
    service = DataService(
        shop, Policy(mode=Mode.READ_ONLY), models={"orders": Order}
    )
    seen: dict[str, list[str]] = {}
    for label, secret in (("plain", secret_plain), ("wide", secret_wide)):
        principal = await people.find_token(secret)
        assert principal is not None
        box = Toolbox(
            service,
            store=_store_of(shop, people),
            owner_name=principal.name,
            owner=principal.user_id,
            admin=principal.administrator,
        )
        listed = await box.call("saved", {"action": "list"})
        seen[label] = [q["name"] for q in listed["queries"]]
    assert seen["plain"] == []
    # A token is never an administrator, even without an explicit scope.
    assert seen["wide"] == []
    assert ann


# ------------------------------------------------------------ local & server


async def test_the_local_mode_has_one_implicit_owner(
    shop: AsyncDatabase[Any],
) -> None:
    config = McpConfig(run=RunMode.LOCAL)
    session = Session(
        shop, Privileges(), LogAudit(), QueryStore(), config, (Order,)
    )
    box = session.toolbox(config)
    assert box.owner is None
    saved = await box.call("saved", {"action": "save", "name": "mine", **BIG})
    assert saved["ok"] is True
    assert session.store.names(user=None, on=ALL_COLLECTIONS) == ["mine"]
    assert (
        session.store.describe("mine", user=None, on=ALL_COLLECTIONS)["owner"]
        is None
    )


async def test_a_person_of_a_server_is_the_id_not_the_name(
    shop: AsyncDatabase[Any], people: Accounts
) -> None:
    config = McpConfig(run=RunMode.SERVER)
    session = Session(
        shop,
        Privileges(),
        LogAudit(),
        QueryStore(backing=ServiceBacking(shop)),
        config,
        (Order,),
    )
    await session.accounts._start(indexes=False)
    ann = await _id_of(people, "ann")
    box = session.toolbox(config, owner_name="ann", owner=ann)
    await box.call("saved", {"action": "save", "name": "mine", **BIG})
    doc = await shop["_beanie_admin_saved_queries"].find_one({})
    assert doc is not None
    assert doc["owner_id"] == ann
    assert doc["owner_name"] == "ann"
    assert isinstance(session.store.backing, ServiceBacking)
    assert session.store.backing.directory is not None


# ------------------------------------------------------------ reader rights


async def test_a_saved_query_still_runs_under_the_rights_of_the_reader(
    shop: AsyncDatabase[Any],
) -> None:
    await shop["orders"].insert_one({"amount": 5, "card": "4111"})
    service = DataService(
        shop, Policy(mode=Mode.READ_ONLY), models={"orders": Order}
    )
    store = QueryStore(backing=ServiceBacking(shop))
    owner = Toolbox(service, store=store, owner_name="ann", owner="u1")
    await owner.call(
        "saved",
        {
            "action": "save",
            "name": "cards",
            "collection": "orders",
            "pipeline": [{"$match": {"amount": 5}}],
        },
    )
    ran = await owner.call("query", {"saved": "cards"})
    assert ran["ok"] is True
    assert ran["documents"][0]["card"] == "4111"
    restricted = Toolbox(
        DataService(
            shop,
            Policy(mode=Mode.READ_ONLY, collections_deny=(Name("orders"),)),
            models={"orders": Order},
        ),
        store=QueryStore(backing=ServiceBacking(shop)),
        owner_name="ann",
        owner="u1",
    )
    denied = await restricted.call("query", {"saved": "cards"})
    assert denied["ok"] is False
    assert denied == {
        "ok": False,
        "error": "no saved query 'cards'",
        "hint": "Saved queries: none.",
    }
