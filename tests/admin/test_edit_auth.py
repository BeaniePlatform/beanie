"""Feature tests for edit journal privileges against an authenticated MongoDB server."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import pytest
from pymongo import AsyncMongoClient

from beanie import Document, DocumentConfig
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    AdminClient,
    open_admin_client,
    open_embedded_client,
)
from tests.support.admin_flow import edit_inline
from tests.support.database import unique_database_name

ADMIN_URI = os.environ.get("BEANIE_AUTH_MONGODB_URI")

pytestmark = [
    pytest.mark.feature,
    pytest.mark.skipif(
        not ADMIN_URI, reason="BEANIE_AUTH_MONGODB_URI is not set"
    ),
]

PASSWORD = "pw-" + uuid.uuid4().hex
TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
JOURNAL_COLLECTION = journal_collection(SERVICE_COLLECTION)


class Order(Document):
    beanie_config = DocumentConfig(name="orders")
    num: int
    status: str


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
    name = unique_database_name("admin_edit_auth")
    db = admin[name]
    await db["orders"].insert_many(
        [{"num": i, "status": "paid"} for i in range(3)]
    )
    await db.command(
        "createRole",
        "data_only",
        privileges=[
            {
                "resource": {"db": name, "collection": "orders"},
                "actions": [
                    "find",
                    "insert",
                    "update",
                    "remove",
                    "listIndexes",
                ],
            },
            {
                "resource": {"db": name, "collection": ""},
                "actions": ["listCollections"],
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
                        "listIndexes",
                    ],
                }
                for suffix in ("_panel_sessions", "_panel_notebook_rights")
            ),
        ],
        roles=[],
    )
    for user, roles in {
        "data": ["data_only"],
        "all": ["readWrite"],
        "looker": ["read"],
    }.items():
        await db.command("createUser", user, pwd=PASSWORD, roles=roles)
    try:
        yield name
    finally:
        await admin.drop_database(name)
        await admin.close()


async def _change_status(
    client: AdminClient, database: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    admin: AsyncMongoClient[Any] = AsyncMongoClient(ADMIN_URI)
    try:
        doc = await admin[database]["orders"].find_one({"num": 1})
    finally:
        await admin.close()
    assert doc is not None
    return doc, await edit_inline(
        client, "orders", doc["_id"], {"status": "refunded"}
    )


async def _status_of(
    database: str, doc: dict[str, Any]
) -> tuple[str, list[str]]:
    admin: AsyncMongoClient[Any] = AsyncMongoClient(ADMIN_URI)
    try:
        found = await admin[database]["orders"].find_one({"_id": doc["_id"]})
        names = await admin[database].list_collection_names()
    finally:
        await admin.close()
    assert found is not None
    return str(found["status"]), names


async def test_a_user_who_may_write_everything_can_edit_and_is_journaled(
    world: str,
) -> None:
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(_uri_for("all", world))
    try:
        async with open_embedded_client(
            mongo[world],
            config_options={"connect_timeout_ms": 5000},
            models=[Order],
        ) as client:
            doc, response = await _change_status(client, world)
    finally:
        await mongo.close()
    assert response["status"] == "saved", response
    status, names = await _status_of(world, doc)
    assert status == "refunded"
    assert JOURNAL_COLLECTION in names


async def test_a_user_who_may_not_write_the_journal_cannot_change_anything(
    world: str,
) -> None:
    mongo: AsyncMongoClient[Any] = AsyncMongoClient(_uri_for("data", world))
    try:
        async with open_embedded_client(
            mongo[world],
            config_options={"connect_timeout_ms": 5000},
            models=[Order],
        ) as client:
            doc, response = await _change_status(client, world)
    finally:
        await mongo.close()
    assert response["status"] == "error"
    assert "nothing was changed" in response["errors"][0]
    assert JOURNAL_COLLECTION in response["errors"][0]
    status, names = await _status_of(world, doc)
    assert status == "paid"
    assert JOURNAL_COLLECTION not in names


async def test_a_user_who_may_only_read_gets_no_editor_and_no_save(
    world: str,
) -> None:
    admin: AsyncMongoClient[Any] = AsyncMongoClient(ADMIN_URI)
    try:
        doc = await admin[world]["orders"].find_one({"num": 1})
    finally:
        await admin.close()
    assert doc is not None
    async with open_admin_client(
        config=AdminConfig(key=KEY, connect_timeout_ms=5000),
        uri=_uri_for("looker", world),
        database_name=world,
        models=[Order],
    ) as client:
        page = await client.get(f"/c/orders/d/{doc['_id']}")
        saved = await client.post(
            "/c/orders/inline",
            json={"documents": [{"id": str(doc["_id"]), "fields": []}]},
            headers=TOKEN,
        )
        listing = await client.get("/c/orders")
    assert page.status_code == 200
    assert "data-inline" not in page.text
    assert saved.status_code == 403
    assert listing.status_code == 200
    assert "New document" not in listing.text
