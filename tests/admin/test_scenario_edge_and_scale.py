"""Panel corners: caps on how much one request or one page may touch, odd text, soft-deleted exports, huge documents."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Callable
from decimal import Decimal
from html import unescape
from typing import Any
from urllib.parse import quote

import pytest
from bson import Binary, Decimal128, ObjectId
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import Link
from beanie.platform.admin import ActionContext, AdminConfig, ModelAdmin
from beanie.platform.admin._shell import MAX_JUMP_COLLECTIONS
from tests.support.admin import KEY
from tests.support.admin_flow import (
    TOKEN,
    edit_inline,
    editable_fields,
    notice_of,
)
from tests.support.database import init_on

pytestmark = pytest.mark.scenario


class Ticket(Document):
    title: str

    class Settings:
        name = "es_tickets"
        use_state_management = True


class Owner(Document):
    name: str

    class Settings:
        name = "es_owners"


class Invoice(Document):
    title: str
    price: Decimal
    reference: uuid.UUID
    issued: dt.datetime
    owner: Link[Owner] | None = None

    class Settings:
        name = "es_invoices"
        use_soft_delete = True
        use_state_management = True


class Remark(Document):
    text: str

    class Settings:
        name = "es_remarks"
        use_state_management = True


class Archive(Document):
    text: str

    class Settings:
        name = "es_archívé_日本"
        use_state_management = True


class Blob(Document):
    label: str
    deep: dict[str, Any]
    items: list[int]
    wide: dict[str, list[int]]

    class Settings:
        name = "es_blobs"


def _shelf(collection: str) -> type[Document]:
    """A one-field model of a collection, for the tests that need many."""
    settings = type(
        "Settings",
        (),
        {
            "name": collection,
            "__module__": __name__,
            "__qualname__": f"{collection}.Settings",
        },
    )
    return type(
        collection,
        (Document,),
        {
            "__module__": __name__,
            "__qualname__": collection,
            "__annotations__": {"label": str},
            "label": "",
            "Settings": settings,
        },
    )


MODELS: tuple[type[Document], ...] = (
    Ticket,
    Owner,
    Invoice,
    Remark,
    Archive,
    Blob,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS)
    return MODELS


def _sum_up(context: ActionContext) -> str:
    """Count the selected tickets."""
    return f"Counted {len(context.ids)} tickets."


class TicketAdmin(ModelAdmin):
    list_per_page = 10
    actions = [_sum_up]


async def test_adm_81_an_empty_filter_and_a_page_past_the_end_render_cleanly(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["es_tickets"].insert_many(
        [{"title": f"ticket {i:02d}"} for i in range(30)]
    )
    client = await make_client(models=[Ticket], registry={Ticket: TicketAdmin})
    empty = await client.get(
        "/c/es_tickets", params={"f": "title|is|no such title"}
    )
    assert empty.status_code == 200
    assert "No documents match this filter." in empty.text
    assert "ticket 00" not in empty.text
    first = await client.get("/c/es_tickets?view=table")
    assert first.status_code == 200
    assert "ticket 00" in first.text
    assert "ticket 09" in first.text
    assert "ticket 10" not in first.text
    last = await client.get("/c/es_tickets?view=table&page=3")
    assert last.status_code == 200
    assert "ticket 29" in last.text
    assert "ticket 20" in last.text
    assert "ticket 19" not in last.text
    beyond = await client.get("/c/es_tickets?view=table&page=999")
    assert beyond.status_code == 200
    assert "ticket 00" not in beyond.text
    assert "ticket 29" not in beyond.text
    assert await scratch_db["es_tickets"].count_documents({}) == 30

    # a search by id across more collections than the jump looks into
    letters = "abcdefghijklmnopqrstuvwxyz"
    names = [
        f"es_shelf_{letters[number // 26]}{letters[number % 26]}"
        for number in range(MAX_JUMP_COLLECTIONS + 5)
    ]
    shelves = [_shelf(name) for name in names]
    await init_on(scratch_db, *shelves, skip_indexes=True)
    wide = await make_client(models=shelves)
    near, far = ObjectId(), ObjectId()
    await scratch_db[names[0]].insert_one({"_id": near, "label": "near"})
    await scratch_db[names[-1]].insert_one({"_id": far, "label": "far"})
    found = await wide.get("/jump", params={"go": str(near)})
    assert found.status_code == 303
    assert found.headers["location"] == f"/c/{names[0]}/d/{near}"
    missed = await wide.get("/jump", params={"go": str(far)})
    assert missed.status_code == 404
    assert (
        f"no document has that id in the first {MAX_JUMP_COLLECTIONS} of "
        f"the {len(names)} collections you can open."
    ) in unescape(missed.text)


async def test_adm_82_a_request_over_the_write_cap_is_refused_before_it_writes(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["es_tickets"].insert_many(
        [{"title": f"ticket {i:03d}"} for i in range(150)]
    )
    ids = [str(d["_id"]) async for d in scratch_db["es_tickets"].find()]
    config = AdminConfig(
        key=KEY, max_affected=100, analysis_max_rows=50, max_limit=20
    )
    client = await make_client(
        config, models=[Ticket], registry={Ticket: TicketAdmin}
    )
    # the cap of a pick is the smaller of the fixed 100 and `max_limit`
    for path in ("/action", "/action/run"):
        refused = await client.post(
            f"/c/es_tickets{path}",
            data={"action": "_sum_up", "id": ids[:101]},
            headers=TOKEN,
        )
        assert refused.status_code == 400, path
        assert "An action runs on at most 20 documents" in notice_of(
            refused.text
        )
    refused = await client.post(
        "/c/es_tickets/delete", data={"ids": ids[:101]}, headers=TOKEN
    )
    assert refused.status_code == 400
    assert "At most 100 documents can be picked at a time" in notice_of(
        refused.text
    )
    exported = await client.get(
        "/c/es_tickets/export", params={"format": "json", "ids": ids[:101]}
    )
    assert exported.status_code == 400
    assert "At most 100 documents can be picked at a time" in exported.text
    picked = await client.get(
        "/c/es_tickets/export", params={"format": "csv", "ids": ids[:100]}
    )
    assert picked.status_code == 200
    assert len(picked.text.splitlines()) == 1 + 20
    matching_120 = await client.post(
        "/c/es_tickets/delete",
        data={"f": "title|above|ticket 029"},
        headers=TOKEN,
    )
    assert matching_120.status_code == 400
    assert "matches more than 100 documents" in notice_of(matching_120.text)
    assert "Narrow the filter" in notice_of(matching_120.text)
    assert await scratch_db["es_tickets"].count_documents({}) == 150

    refused = await client.get("/c/es_tickets/analysis?s=limit|51")
    assert "a limit is between 1 and 50" in refused.text
    allowed = await client.get("/c/es_tickets/analysis?s=limit|50&view=table")
    assert allowed.status_code == 200
    assert "a limit is between 1 and 50" not in allowed.text
    body = allowed.text.split("<tbody>", 1)[1].split("</tbody>")[0]
    assert body.count("<tr") == 20


async def test_adm_85_odd_text_is_escaped_and_kept_and_a_crlf_makes_no_phantom_change(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    script = "<script>alert(1)</script>"
    odd = "😀 日本語 مرحبا " + script
    await scratch_db["es_remarks"].insert_many(
        [{"text": odd}, {"text": "a\r\nb"}]
    )
    await scratch_db["es_archívé_日本"].insert_one({"text": odd})
    client = await make_client(models=[Remark, Archive])
    odd_row = await scratch_db["es_remarks"].find_one({"text": odd})
    assert odd_row is not None
    odd_id = odd_row["_id"]
    for path in (
        "/c/es_remarks",
        "/c/es_remarks?view=json",
        "/c/es_remarks?view=table",
        f"/c/es_remarks/d/{odd_id}",
    ):
        page = await client.get(path)
        assert page.status_code == 200, path
        assert "<script>alert(1)" not in page.text, path
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text, path
        assert "😀 日本語 مرحبا" in page.text, path

    crlf_row = await scratch_db["es_remarks"].find_one({"text": "a\r\nb"})
    assert crlf_row is not None
    crlf_id = crlf_row["_id"]
    shown = await client.get(f"/c/es_remarks/d/{crlf_id}")
    old = editable_fields(shown.text)["text"]["data-old"] or ""
    unchanged = await edit_inline(client, "es_remarks", crlf_id, {"text": old})
    assert unchanged["status"] == "unchanged", unchanged
    stored = await scratch_db["es_remarks"].find_one({"_id": crlf_id})
    assert stored is not None
    assert stored["text"] == "a\r\nb"

    address = "/c/" + quote("es_archívé_日本", safe="")
    assert (await client.get(address)).status_code == 200
    for fmt in ("csv", "json"):
        exported = await client.get(
            f"{address}/export", params={"format": fmt}
        )
        assert exported.status_code == 200
        disposition = exported.headers["content-disposition"]
        assert disposition.startswith("attachment;")
        assert all(ord(c) < 128 for c in disposition), disposition
        assert odd in exported.text


async def test_adm_86_an_export_leaves_out_soft_deleted_rows_until_asked_and_keeps_every_type(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    owner = (
        await scratch_db["es_owners"].insert_one({"name": "Ann"})
    ).inserted_id
    reference = uuid.uuid4()
    price = "12345678901234567890.123456789"
    await scratch_db["es_invoices"].insert_many(
        [
            {
                "title": "live",
                "price": Decimal128(price),
                "reference": Binary.from_uuid(reference),
                "issued": dt.datetime(2026, 1, 2, 3, 4, 5),
                "owner": {"$ref": "es_owners", "$id": owner},
            },
            {
                "title": "gone",
                "price": Decimal128("1"),
                "reference": Binary.from_uuid(reference),
                "issued": dt.datetime(2026, 1, 2),
                "_deleted_at": dt.datetime(2026, 1, 3),
            },
        ]
    )
    client = await make_client(models=[Owner, Invoice])
    plain_csv = await client.get("/c/es_invoices/export?format=csv")
    assert plain_csv.status_code == 200
    rows = plain_csv.text.splitlines()
    assert len(rows) == 2
    assert "live" in rows[1]
    assert "gone" not in plain_csv.text
    assert price in rows[1]
    assert str(reference) in rows[1]
    assert "2026-01-02 03:04:05" in rows[1]
    assert str(owner) in rows[1]
    with_deleted = await client.get(
        "/c/es_invoices/export?format=csv&deleted=1"
    )
    assert len(with_deleted.text.splitlines()) == 3
    assert "gone" in with_deleted.text

    plain_json = await client.get("/c/es_invoices/export?format=json")
    assert plain_json.status_code == 200
    assert '"title": "live"' in plain_json.text
    assert "gone" not in plain_json.text
    assert f'"$numberDecimal": "{price}"' in plain_json.text
    assert '"$date": "2026-01-02T03:04:05Z"' in plain_json.text
    assert '"$ref": "es_owners"' in plain_json.text
    both = await client.get("/c/es_invoices/export?format=json&deleted=1")
    assert '"title": "gone"' in both.text
    assert '"title": "live"' in both.text


async def test_adm_87_a_huge_document_renders_inside_its_bounds_and_says_what_it_left_out(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    deep: dict[str, Any] = {"bottom": "reached"}
    for level in range(12):
        deep = {f"level{level}": deep}
    document = {
        "label": "huge",
        "deep": deep,
        "items": list(range(150)),
        "wide": {f"group{i:02d}": list(range(100)) for i in range(20)},
    }
    doc_id = (await scratch_db["es_blobs"].insert_one(document)).inserted_id
    client = await make_client(models=[Blob])
    for view in ("", "?view=json", "?view=table"):
        page = await client.get("/c/es_blobs" + view)
        assert page.status_code == 200, view
        assert "huge" in page.text, view
    listed = await client.get("/c/es_blobs")
    assert "and 50 more, open the document for the rest" in listed.text
    # the 1500-node budget cuts the long arrays of `wide` after the first 100
    assert re.findall(r"and (\d+) more, open the document", listed.text) == [
        "50",
        "27",
        "6",
    ]
    assert "deeper levels are not shown, open the document" in listed.text
    as_json = await client.get("/c/es_blobs?view=json")
    assert "and 50 more, open the document for the rest" in as_json.text
    assert "{...}" in as_json.text
    as_table = await client.get("/c/es_blobs?view=table")
    # the table cuts nothing: a cell states the size of what it holds
    assert "[150]" in as_table.text
    assert "20 keys" in as_table.text
    opened = await client.get(f"/c/es_blobs/d/{doc_id}")
    assert opened.status_code == 200
    # the document page is the whole document: nothing is left out
    assert "group19" in opened.text
    assert "reached" in opened.text
    assert "more, open the document" not in opened.text
