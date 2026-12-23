"""The access layer against an authenticated MongoDB server.

Requires `BEANIE_AUTH_MONGODB_URI` pointing at a MongoDB server started with
authentication and an administrator account; skipped when unset."""

from __future__ import annotations

import contextlib
import os
import uuid
from collections.abc import AsyncIterator, Mapping
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import pytest
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure

from beanie import Document
from beanie._modes import Mode
from beanie._odm.privileges import probe
from beanie._odm.utils.driver_errors import OperationFailureDriverError
from beanie._rights import Right
from beanie.exceptions import AccessError, PolicyError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import SERVICE_COLLECTION, Accounts
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on

ADMIN_URI = os.environ.get("BEANIE_AUTH_MONGODB_URI")

pytestmark = [
    pytest.mark.feature,
    pytest.mark.skipif(
        not ADMIN_URI, reason="BEANIE_AUTH_MONGODB_URI is not set"
    ),
]

PASSWORD = "pw-" + uuid.uuid4().hex


def _uri_for(user: str, database: str) -> str:
    parts = urlsplit(ADMIN_URI or "")
    host = parts.netloc.rpartition("@")[2]
    return urlunsplit(
        (
            parts.scheme,
            f"{quote(user)}:{quote(PASSWORD)}@{host}",
            "/",
            f"authSource={database}",
            "",
        )
    )


@pytest.fixture
async def world() -> AsyncIterator[str]:
    admin: AsyncMongoClient[Any] = AsyncMongoClient(ADMIN_URI)
    name = f"beanie_auth_{uuid.uuid4().hex[:10]}"
    db = admin[name]
    await db["orders"].insert_many([{"n": i, "pin": "1234"} for i in range(3)])
    await db["secrets"].insert_one({"key": "value"})
    await db.command(
        "createRole",
        "no_delete",
        privileges=[
            {
                "resource": {"db": name, "collection": ""},
                "actions": ["find", "insert", "update"],
            }
        ],
        roles=[],
    )
    await db.command(
        "createRole",
        "orders_only",
        privileges=[
            {
                "resource": {"db": name, "collection": "orders"},
                "actions": ["find", "listIndexes", "collStats"],
            }
        ],
        roles=[],
    )
    await db.command(
        "createRole",
        "service_writer",
        privileges=[
            {
                "resource": {"db": name, "collection": ""},
                "actions": ["find", "listIndexes", "listCollections"],
            },
            *(
                {
                    "resource": {
                        "db": name,
                        "collection": SERVICE_COLLECTION + suffix,
                    },
                    "actions": [
                        "find",
                        "insert",
                        "update",
                        "remove",
                        "createIndex",
                        "createCollection",
                        "listIndexes",
                    ],
                }
                for suffix in (
                    "",
                    "_users",
                    "_identifiers",
                    "_roles",
                    "_roles_guard",
                    "_tokens",
                )
            ),
        ],
        roles=[],
    )
    for user, roles in {
        "service": ["service_writer"],
        "reader": ["read"],
        "writer": ["readWrite"],
        "nodeleter": ["no_delete"],
        "narrow": ["orders_only"],
        "nobody": [],
    }.items():
        await db.command("createUser", user, pwd=PASSWORD, roles=roles)
    yield name
    await admin.drop_database(name)
    await admin.close()


class Order(Document):
    n: int
    pin: str = ""

    class Settings:
        name = "orders"


async def _connect(
    world: str,
    user: str,
    mode: Mode = Mode.FULL,
    models: Mapping[str, type[Document]] | None = None,
    **policy: Any,
) -> tuple[AsyncMongoClient[Any], DataService]:
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        _uri_for(user, world), serverSelectionTimeoutMS=5000
    )
    database = client[world]
    # a login that may not list collections cannot bind a model; the
    # service still asks the server, which refuses in its own words
    with contextlib.suppress(OperationFailureDriverError):
        await init_on(database, Order, skip_indexes=True)
    service = DataService(
        database,
        Policy(mode=mode, **policy),
        privileges=await probe(database),
        models={"orders": Order} if models is None else models,
    )
    return client, service


async def test_the_server_reports_limited_privileges(world: str) -> None:
    client, service = await _connect(world, "reader")
    try:
        granted = service.privileges.granted(world, ["orders"])
        assert granted is not None
        assert granted["orders"] == Mode.READ_ONLY.rights
    finally:
        await client.close()


async def test_a_read_only_user_cannot_write_even_in_full_mode(
    world: str,
) -> None:
    client, service = await _connect(world, "reader")
    try:
        names = {c.name: c.rights for c in await service.collections()}
        assert names["orders"] == Mode.READ_ONLY.rights
        page = await service.find("orders")
        assert len(page.documents) == 3
        with pytest.raises(PolicyError):
            await service.insert("orders", [{"n": 9}])
        with pytest.raises(PolicyError):
            await service.update(
                "orders", {"n": 1}, {"$set": {"n": 5}}, many=True
            )
        with pytest.raises(PolicyError):
            await service.delete("orders", {"n": 1}, many=True)
    finally:
        await client.close()


async def test_a_read_write_user_gets_everything_in_full_mode(
    world: str,
) -> None:
    client, service = await _connect(world, "writer")
    try:
        result = await service.insert("orders", [{"n": 10}])
        assert result.affected == 1
        found = await service.delete("orders", {"n": 10}, many=False)
        assert found.affected == 1
    finally:
        await client.close()


async def test_a_user_who_cannot_delete_may_still_update(world: str) -> None:
    client, service = await _connect(world, "nodeleter")
    try:
        changed = await service.update(
            "orders", {"n": 1}, {"$set": {"seen": True}}, many=False
        )
        assert changed.affected == 1
        with pytest.raises(PolicyError, match=r"(?i)delete"):
            await service.delete("orders", {"n": 1}, many=False)
    finally:
        await client.close()


async def test_a_user_with_one_collection_sees_only_that_one(
    world: str,
) -> None:
    client, service = await _connect(world, "narrow", Mode.READ_ONLY)
    try:
        listed = {c.name: c.rights for c in await service.collections()}
        assert "orders" in listed
        assert Right.READ in listed["orders"]
        assert "secrets" not in listed or not listed["secrets"]
        with pytest.raises(PolicyError):
            await service.find("secrets")
        page = await service.find("orders")
        assert len(page.documents) == 3
    finally:
        await client.close()


async def test_a_user_with_no_rights_gets_a_readable_error(world: str) -> None:
    client, service = await _connect(world, "nobody", Mode.READ_ONLY)
    try:
        with pytest.raises(AccessError) as caught:
            await service.find("orders")
        assert caught.value.beanie_hint
        assert "Traceback" not in str(caught.value)
    finally:
        await client.close()


async def test_a_refusal_by_the_server_is_audited_as_a_failure(
    world: str,
) -> None:
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        _uri_for("nobody", world), serverSelectionTimeoutMS=5000
    )
    try:
        audit = MemoryAudit()
        service = DataService(
            client[world],
            Policy(mode=Mode.READ_ONLY),
            audit=audit,
            models={"orders": Order},
        )
        with pytest.raises(AccessError):
            await service.find("orders")
        assert audit.events[-1].ok is False
    finally:
        await client.close()


async def test_the_toolbox_answers_a_limited_user_without_crashing(
    world: str,
) -> None:
    client, service = await _connect(world, "reader")
    try:
        box = Toolbox(service)
        database = await box.call("describe", {})
        assert database["ok"] is True
        orders = next(
            c for c in database["collections"] if c["name"] == "orders"
        )
        assert orders["can"] == ["aggregate", "export", "history", "read"]
        change = await box.call(
            "query", {"collection": "orders", "pipeline": [{"$count": "n"}]}
        )
        assert change["documents"] == [{"n": 3}]
    finally:
        await client.close()


async def test_a_user_who_cannot_list_indexes_still_gets_a_schema(
    world: str,
) -> None:
    client, service = await _connect(
        world, "nodeleter", models={"orders": Order}
    )
    try:
        schema = await service.schema("orders")
        assert {f.name for f in schema.root.fields} >= {"n", "pin"}
        assert any("may not list indexes" in note for note in schema.notes)
    finally:
        await client.close()


async def test_the_toolbox_works_for_a_user_with_one_collection(
    world: str,
) -> None:
    client, service = await _connect(world, "narrow", Mode.READ_ONLY)
    try:
        box = Toolbox(service)
        database = await box.call("describe", {})
        assert database["ok"] is True
        described = await box.call(
            "describe", {"topic": "collection", "collection": "orders"}
        )
        assert described["ok"] is True
        counted = await box.call(
            "query", {"collection": "orders", "pipeline": [{"$count": "n"}]}
        )
        assert counted["documents"] == [{"n": 3}]
        refused = await box.call(
            "query", {"query": {"from": "secrets", "steps": []}}
        )
        assert refused["ok"] is False
        assert refused["hint"]
    finally:
        await client.close()


async def test_accounts_need_the_right_to_write_the_service_collection(
    world: str,
) -> None:
    client, service = await _connect(world, "reader")
    try:

        async def _create_as_reader() -> None:
            accounts = Accounts(service.database)
            await accounts._start()
            await accounts.create_user("ann", ["viewer"])

        with pytest.raises(AccessError) as caught:
            await _create_as_reader()
        assert isinstance(caught.value.__cause__, OperationFailure)
        assert caught.value.__cause__.code == 13
    finally:
        await client.close()


async def test_a_user_with_write_only_on_the_service_collection_can_run_it(
    world: str,
) -> None:
    client, service = await _connect(world, "service", Mode.READ_ONLY)
    try:
        accounts = Accounts(service.database)
        await accounts._start()
        await accounts.create_role(
            AccessRole(
                name="editor",
                mode=Mode.NO_DELETE,
                collections=Collections.ALL,
                rights=frozenset(
                    {Right.READ, Right.QUERY, Right.CREATE, Right.EDIT}
                ),
            )
        )
        await accounts.create_user("ann", ["editor"])
        secret, _ = await accounts.create_token("ann", "laptop")
        principal = await accounts.find_token(secret)
        assert principal is not None
        assert principal.name == "ann"
        with pytest.raises(PolicyError):
            await service.insert("orders", [{"n": 9}])
        assert (await service.find("orders")).documents
    finally:
        await client.close()
