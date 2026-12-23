"""Feature tests for inline editing on document, list, table, and JSON views."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access import Mode
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    AdminClient,
    failpoint_database,
    keep_edit_log_in_database,
    open_admin_client,
    with_edit_log_in_database,
)
from tests.support.database import init_on
from tests.support.failpoint import failpoint

pytestmark = pytest.mark.feature


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """The panels of this module keep their edit log in the database."""
    return with_edit_log_in_database(make_client)


TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
FIRST = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)


class Order(Document):
    num: int = 0
    status: str = ""
    total: float = 0.0
    created_at: dt.datetime | None = None
    note: str | None = None
    address: dict[str, Any] = {}
    password: str = ""

    class Settings:
        name = "orders"
        use_state_management = True


MODELS: tuple[type[Document], ...] = (Order,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def shop(scratch_db: AsyncDatabase[Any]) -> AsyncDatabase[Any]:
    await init_on(scratch_db, Order)
    await scratch_db["orders"].insert_many(
        [
            {
                "num": i,
                "status": "paid" if i % 2 else "shipped",
                "total": float(i * 10),
                "created_at": FIRST + dt.timedelta(days=i),
                "note": None,
                "address": {"city": "Rome"},
                "password": f"secret-{i}",
            }
            for i in range(4)
        ]
    )
    return scratch_db


async def _doc(db: AsyncDatabase[Any], num: int) -> dict[str, Any]:
    row = await db["orders"].find_one({"num": num})
    assert row is not None
    return row


def _field(
    name: str, old: str, new: str, force: bool = False
) -> dict[str, Any]:
    return {"name": name, "old": old, "new": new, "force": force}


async def _send(
    client: AdminClient, *documents: tuple[Any, list[dict[str, Any]]]
) -> httpx2.Response:
    body = {
        "documents": [
            {"id": str(doc_id), "fields": fields}
            for doc_id, fields in documents
        ]
    }
    return await client.post("/c/orders/inline", json=body, headers=TOKEN)


async def test_one_changed_field_is_saved_and_journaled(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    reply = await _send(
        client, (row["_id"], [_field("status", "paid", "refunded")])
    )
    assert reply.status_code == 200, reply.text
    [result] = reply.json()["results"]
    assert result["status"] == "saved"
    assert (await _doc(shop, 1))["status"] == "refunded"
    entries = [
        e
        async for e in shop[journal_collection(SERVICE_COLLECTION)].find(
            {"security": False}
        )
    ]
    assert entries[-1]["action"] == "change"
    assert entries[-1]["detail"]["changes"]["status"] == {"changed": True}


async def test_the_new_value_keeps_the_type_of_the_old_one(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 2)
    await _send(client, (row["_id"], [_field("total", "20.0", "199.5")]))
    assert (await _doc(shop, 2))["total"] == pytest.approx(199.5)


async def test_an_object_is_changed_as_json_text(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    old = '{\n  "city": "Rome"\n}'
    new = '{"city": "Oslo", "zip": "0150"}'
    reply = await _send(client, (row["_id"], [_field("address", old, new)]))
    assert reply.json()["results"][0]["status"] == "saved", reply.text
    assert (await _doc(shop, 1))["address"] == {"city": "Oslo", "zip": "0150"}


async def test_a_value_changed_by_someone_else_is_a_conflict(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    await shop["orders"].update_one(
        {"_id": row["_id"]}, {"$set": {"status": "refunded"}}
    )
    reply = await _send(
        client, (row["_id"], [_field("status", "paid", "shipped")])
    )
    [result] = reply.json()["results"]
    assert result["status"] == "conflict"
    assert result["conflicts"] == [
        {"name": "status", "current": "refunded", "null": False}
    ]
    assert (await _doc(shop, 1))["status"] == "refunded"


async def test_a_forced_field_overwrites_the_newer_value(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    await shop["orders"].update_one(
        {"_id": row["_id"]}, {"$set": {"status": "refunded"}}
    )
    reply = await _send(
        client,
        (row["_id"], [_field("status", "paid", "shipped", force=True)]),
    )
    assert reply.json()["results"][0]["status"] == "saved"
    assert (await _doc(shop, 1))["status"] == "shipped"


async def test_a_value_that_cannot_be_read_is_an_error(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 2)
    reply = await _send(
        client, (row["_id"], [_field("total", "20.0", "lots")])
    )
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert "total" in result["errors"][0]
    assert (await _doc(shop, 2))["total"] == pytest.approx(20.0)


async def test_documents_are_saved_independently(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    one, two = await _doc(shop, 1), await _doc(shop, 2)
    await shop["orders"].update_one(
        {"_id": two["_id"]}, {"$set": {"status": "lost"}}
    )
    reply = await _send(
        client,
        (one["_id"], [_field("status", "paid", "refunded")]),
        (two["_id"], [_field("status", "shipped", "paid")]),
    )
    statuses = [r["status"] for r in reply.json()["results"]]
    assert statuses == ["saved", "conflict"]
    assert [r["id"] for r in reply.json()["results"]] == [
        str(one["_id"]),
        str(two["_id"]),
    ]
    assert (await _doc(shop, 1))["status"] == "refunded"
    assert (await _doc(shop, 2))["status"] == "lost"


async def test_the_id_and_unknown_fields_cannot_be_changed(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    reply = await _send(
        client,
        (
            row["_id"],
            [
                _field("_id", str(row["_id"]), "x"),
                _field("nothing", "", "x"),
            ],
        ),
    )
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert len(result["errors"]) == 2


async def test_a_document_that_is_gone_is_reported(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    await shop["orders"].delete_one({"_id": row["_id"]})
    reply = await _send(
        client, (row["_id"], [_field("status", "paid", "refunded")])
    )
    assert reply.json()["results"][0]["status"] == "missing"


async def test_a_read_only_panel_refuses(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(AdminConfig(key=KEY, mode=Mode.READ_ONLY))
    row = await _doc(shop, 1)
    reply = await _send(
        client, (row["_id"], [_field("status", "paid", "refunded")])
    )
    assert reply.status_code == 403
    assert (await _doc(shop, 1))["status"] == "paid"


async def test_a_request_without_changes_is_refused(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    reply = await client.post(
        "/c/orders/inline", json={"documents": []}, headers=TOKEN
    )
    assert reply.status_code == 400
    bad = await client.post(
        "/c/orders/inline", content="not json", headers=TOKEN
    )
    assert bad.status_code == 400


async def test_a_request_without_the_token_is_refused(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    reply = await client.post(
        "/c/orders/inline",
        json={"documents": [{"id": str(row["_id"]), "fields": []}]},
    )
    assert reply.status_code == 403


async def test_the_document_page_marks_the_fields_that_can_be_changed(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    page = (await client.get(f"/c/orders/d/{row['_id']}")).text
    assert 'data-inline="' in page
    assert f'data-id="{row["_id"]}"' in page
    assert 'data-field="status"' in page
    assert 'data-old="paid"' in page
    assert 'data-widget="text"' in page
    assert 'data-widget="json"' in page
    assert 'aria-label="Edit status"' in page
    assert 'data-field="_id"' not in page
    assert 'id="inline-bar"' in page
    assert "static/inline.js" in page


async def test_a_read_only_panel_shows_no_pencils(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(AdminConfig(key=KEY, mode=Mode.READ_ONLY))
    row = await _doc(shop, 1)
    page = (await client.get(f"/c/orders/d/{row['_id']}")).text
    assert "data-inline" not in page
    assert "data-field=" not in page
    assert "inline-pencil" not in page


async def test_a_locked_field_has_no_pencil(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(AdminConfig(key=KEY))
    row = await _doc(shop, 1)
    page = (await client.get(f"/c/orders/d/{row['_id']}")).text
    assert 'data-field="_id"' not in page
    assert 'data-field="password"' in page
    assert 'data-field="status"' in page


async def test_a_list_card_marks_its_fields_and_the_document(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    page = (await client.get("/c/orders")).text
    assert f'data-doc data-id="{row["_id"]}"' in page
    assert 'data-field="status"' in page
    assert 'data-widget="json"' in page
    assert "data-inline-save" in page
    assert "data-doc-actions" in page
    assert 'id="inline-bar"' in page


async def test_a_table_row_marks_its_plain_cells(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    page = (await client.get("/c/orders?view=table")).text
    assert "<tr" in page
    assert "data-doc" in page
    assert 'data-field="status"' in page
    assert 'data-field="_id"' not in page
    assert page.count("data-inline-pencil") >= 4


async def test_a_json_card_marks_its_fields(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    page = (await client.get("/c/orders?view=json")).text
    assert 'data-field="status"' in page
    assert "data-inline-pencil" in page


async def test_a_read_only_list_has_no_pencils(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(AdminConfig(key=KEY, mode=Mode.READ_ONLY))
    for view in ("list", "table", "json"):
        page = (await client.get(f"/c/orders?view={view}")).text
        assert "data-inline" not in page, view
        assert "data-field=" not in page, view
        assert "inline-pencil" not in page, view


async def test_an_unknown_collection_is_refused(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    reply = await client.post(
        "/c/nothing_here/inline",
        json={"documents": [{"id": "1", "fields": [_field("a", "1", "2")]}]},
        headers=TOKEN,
    )
    assert reply.status_code in (400, 404)
    assert (
        "error" in reply.text.lower() or "no collection" in reply.text.lower()
    )


async def test_an_item_that_is_not_a_document_is_an_error(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    reply = await client.post(
        "/c/orders/inline", json={"documents": ["text", 5]}, headers=TOKEN
    )
    assert reply.status_code == 200
    assert [r["status"] for r in reply.json()["results"]] == ["error", "error"]
    assert reply.json()["results"][0]["errors"] == ["Not a document."]


@pytest.mark.parametrize(
    "fields", [[], "text", None, [_field("status", "a", "b")] * 500]
)
async def test_a_document_without_usable_fields_is_an_error(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any], fields: Any
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    reply = await client.post(
        "/c/orders/inline",
        json={"documents": [{"id": str(row["_id"]), "fields": fields}]},
        headers=TOKEN,
    )
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert result["errors"] == ["No fields to save."]


async def test_an_id_that_is_not_an_id_is_an_error_not_a_crash(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    reply = await _send(
        client, ("not-an-object-id", [_field("status", "a", "b")])
    )
    [result] = reply.json()["results"]
    assert reply.status_code == 200
    assert result["status"] in ("error", "missing")


async def test_the_same_value_is_reported_as_unchanged(
    make_client: Callable[..., Any], shop: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Order])
    row = await _doc(shop, 1)
    reply = await _send(
        client, (row["_id"], [_field("status", "paid", "paid", force=True)])
    )
    [result] = reply.json()["results"]
    assert result["status"] == "unchanged"
    assert (await _doc(shop, 1))["status"] == "paid"


@pytest.mark.parametrize(
    "command, expected",
    [
        ("insert", "edit log cannot be written"),
        ("findAndModify", "the database refused the request"),
    ],
)
async def test_a_write_that_fails_is_an_error_with_the_message(
    command: str, expected: str
) -> None:
    async with failpoint_database() as db:
        await init_on(db, Order)
        await db["orders"].insert_one({"num": 1, "status": "paid"})
        row = await _doc(db, 1)
        async with (
            open_admin_client(db, models=[Order]) as client,
            failpoint(
                db.client,
                mode={"times": 1},
                data={"failCommands": [command], "errorCode": 2},
            ),
        ):
            await keep_edit_log_in_database(client)
            reply = await _send(
                client, (row["_id"], [_field("status", "paid", "refunded")])
            )
        [result] = reply.json()["results"]
        assert result["status"] == "error"
        assert expected in result["errors"][0]
        assert (await _doc(db, 1))["status"] == "paid"
