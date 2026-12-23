"""An existing document is changed in place only: every field kind has its pencil, refusals show beside it."""

from __future__ import annotations

import datetime as dt
import html as unescape
import json
import re
from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum
from typing import Any

import pytest
from bson import Decimal128, ObjectId
from bson.dbref import DBRef
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import Link
from beanie.platform.admin import ModelAdmin
from tests.support.admin import AdminClient
from tests.support.admin_flow import TOKEN, edit_inline, editable_fields
from tests.support.database import init_on

pytestmark = pytest.mark.feature

BORN = dt.datetime(2026, 1, 2, 3, 4, 5)


class Phase(StrEnum):
    DRAFT = "draft"
    LIVE = "live"
    DONE = "done"


class Dims(BaseModel):
    w: int = 0
    h: int = 0


class Owner(Document):
    name: str

    class Settings:
        name = "ioe_owners"


class Kit(Document):
    title: str
    pieces: int = 0
    ratio: float = 0.0
    price: Decimal = Decimal("0")
    active: bool = False
    born: dt.datetime
    phase: Phase = Phase.DRAFT
    note: str | None = None
    nick: str | None = None
    owner: Link[Owner]
    dims: Dims
    tags: list[str] = []
    meta: dict[str, Any] = {}

    class Settings:
        name = "ioe_kits"
        use_state_management = True


class Part(Document):
    name: str
    weight: int = 0
    color: str = ""
    size: str = ""

    class Settings:
        name = "ioe_parts"
        use_state_management = True


class PartAdmin(ModelAdmin):
    fields = ["name", "weight", "color", "size"]
    fieldsets = [
        ("Looks", {"fields": ["color", "size"]}),
        ("Numbers", {"fields": ["weight"]}),
    ]


class Bin(Document):
    name: str

    class Settings:
        name = "ioe_bins"
        use_soft_delete = True


MODELS: tuple[type[Document], ...] = (Owner, Kit, Part, Bin)
REGISTRY = {Part: PartAdmin}
KIT_FIELDS = (
    "title",
    "pieces",
    "ratio",
    "price",
    "active",
    "born",
    "phase",
    "note",
    "owner",
    "dims",
    "tags",
    "meta",
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """The panels of this module know a model with fieldsets."""

    async def make(*args: Any, **options: Any) -> Any:
        options.setdefault("registry", REGISTRY)
        return await make_client(*args, **options)

    return make


@pytest.fixture
async def kits(scratch_db: AsyncDatabase[Any]) -> dict[str, Any]:
    """Two owners, a kit with a null note and no nick, a kit with both."""
    first = ObjectId()
    second = ObjectId()
    await scratch_db["ioe_owners"].insert_many(
        [{"_id": first, "name": "Ann"}, {"_id": second, "name": "Ben"}]
    )
    row = {
        "title": "alpha",
        "pieces": 1,
        "ratio": 1.5,
        "price": Decimal128("2.50"),
        "active": False,
        "born": BORN,
        "phase": "draft",
        "note": None,
        "owner": DBRef("ioe_owners", first),
        "dims": {"w": 1, "h": 2},
        "tags": ["x"],
        "meta": {"k": 1},
    }
    plain = (await scratch_db["ioe_kits"].insert_one(dict(row))).inserted_id
    full = (
        await scratch_db["ioe_kits"].insert_one(
            {**row, "title": "beta", "note": "kept", "nick": "bee"}
        )
    ).inserted_id
    return {"plain": plain, "full": full, "first": first, "second": second}


async def _stored(db: AsyncDatabase[Any], doc_id: Any) -> dict[str, Any]:
    row = await db["ioe_kits"].find_one({"_id": doc_id})
    assert row is not None
    return row


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/edit"),
        ("post", "/edit"),
        ("post", "/review"),
        ("post", "/save"),
    ],
)
async def test_the_full_page_edit_routes_are_gone(
    make_client: Callable[..., Any],
    kits: dict[str, Any],
    method: str,
    path: str,
) -> None:
    client: AdminClient = await make_client()
    url = f"/c/ioe_kits/d/{kits['plain']}{path}"
    reply = (
        await client.get(url)
        if method == "get"
        else await client.post(url, data={"rev": "1"}, headers=TOKEN)
    )
    assert reply.status_code in (404, 405), reply.text[:300]
    assert "Review changes" not in reply.text


@pytest.mark.parametrize("view", ["list", "table", "json"])
async def test_no_page_links_to_a_full_page_edit_form(
    make_client: Callable[..., Any], kits: dict[str, Any], view: str
) -> None:
    client: AdminClient = await make_client()
    page = (await client.get(f"/c/ioe_kits?view={view}")).text
    one = (await client.get(f"/c/ioe_kits/d/{kits['plain']}")).text
    for text in (page, one):
        assert "/edit" not in text
        assert ">Edit</a>" not in text


@pytest.mark.parametrize(
    "name, text, check",
    [
        ("title", "gamma", lambda v: v == "gamma"),
        ("pieces", "7", lambda v: v == 7 and isinstance(v, int)),
        ("ratio", "2.25", lambda v: v == 2.25),
        ("price", "9.99", lambda v: v == Decimal128("9.99")),
        ("active", "true", lambda v: v is True),
        (
            "born",
            "2027-03-04 05:06:07",
            lambda v: v == dt.datetime(2027, 3, 4, 5, 6, 7),
        ),
        ("phase", "live", lambda v: v == "live"),
        ("note", "typed", lambda v: v == "typed"),
        ("nick", "bob", lambda v: v == "bob"),
        ("dims", '{"w": 5, "h": 6}', lambda v: v == {"w": 5, "h": 6}),
        ("tags", '["a", "b"]', lambda v: v == ["a", "b"]),
        ("meta", '{"z": [1]}', lambda v: v == {"z": [1]}),
    ],
)
async def test_every_kind_of_field_is_changed_in_the_single_view(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    kits: dict[str, Any],
    name: str,
    text: str,
    check: Callable[[Any], bool],
) -> None:
    client: AdminClient = await make_client()
    result = await edit_inline(client, "ioe_kits", kits["plain"], {name: text})
    assert result["status"] == "saved", result
    assert check((await _stored(scratch_db, kits["plain"]))[name])


async def test_a_link_is_changed_to_another_document_of_its_collection(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    kits: dict[str, Any],
) -> None:
    client: AdminClient = await make_client()
    result = await edit_inline(
        client, "ioe_kits", kits["plain"], {"owner": str(kits["second"])}
    )
    assert result["status"] == "saved", result
    stored = (await _stored(scratch_db, kits["plain"]))["owner"]
    assert stored == DBRef("ioe_owners", kits["second"])


async def test_a_field_the_model_declares_and_the_document_lacks_has_a_pencil(
    make_client: Callable[..., Any], kits: dict[str, Any]
) -> None:
    client: AdminClient = await make_client()
    page = (await client.get(f"/c/ioe_kits/d/{kits['plain']}")).text
    offered = editable_fields(page)
    assert "nick" in offered
    assert "data-null" in offered["nick"]
    assert "not set" in page


async def test_the_null_control_sets_an_optional_field_to_null(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    kits: dict[str, Any],
) -> None:
    client: AdminClient = await make_client()
    result = await edit_inline(
        client, "ioe_kits", kits["full"], null=("note",)
    )
    assert result["status"] == "saved", result
    assert (await _stored(scratch_db, kits["full"]))["note"] is None


@pytest.mark.parametrize("name", ["_id", "unknown_field", "meta.k"])
async def test_a_field_that_is_not_offered_cannot_be_changed(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    kits: dict[str, Any],
    name: str,
) -> None:
    client: AdminClient = await make_client()
    reply = await client.post(
        "/c/ioe_kits/inline",
        json={
            "documents": [
                {
                    "id": str(kits["plain"]),
                    "fields": [{"name": name, "old": "", "new": "x"}],
                }
            ]
        },
        headers=TOKEN,
    )
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert result["errors"] == [f"{name}: this field cannot be changed here"]


@pytest.mark.parametrize("view", ["list", "table", "json"])
async def test_every_kind_of_field_has_a_pencil_in_every_multi_view(
    make_client: Callable[..., Any], kits: dict[str, Any], view: str
) -> None:
    client: AdminClient = await make_client()
    columns = "".join(f"&cols={name}" for name in KIT_FIELDS)
    page = (await client.get(f"/c/ioe_kits?view={view}{columns}")).text
    marked = set(re.findall(r'data-field="([^"]+)"', page))
    assert set(KIT_FIELDS) <= marked, set(KIT_FIELDS) - marked
    assert "_id" not in marked
    first = page.index("data-doc")
    for name in KIT_FIELDS:
        start = page.index(f'data-field="{name}"', first)
        end = page.find("data-field=", start + 10)
        assert "data-value" in page[start : end if end > 0 else None], name


async def test_a_field_with_named_values_offers_them_in_both_views(
    make_client: Callable[..., Any], kits: dict[str, Any]
) -> None:
    client: AdminClient = await make_client()
    one = (await client.get(f"/c/ioe_kits/d/{kits['plain']}")).text
    offered = editable_fields(one)["phase"]
    assert json.loads(offered["data-options"] or "") == [
        "done",
        "draft",
        "live",
    ]
    many = (await client.get("/c/ioe_kits?view=table&cols=phase")).text
    assert (
        editable_fields(many)["phase"]["data-options"]
        == (offered["data-options"])
    )


async def test_a_field_the_model_does_not_declare_cannot_be_added_in_place(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    kits: dict[str, Any],
) -> None:
    client: AdminClient = await make_client()
    page = (await client.get(f"/c/ioe_kits/d/{kits['plain']}")).text
    assert "Name of a new field" not in page
    reply = await client.post(
        "/c/ioe_kits/inline",
        json={
            "documents": [
                {
                    "id": str(kits["plain"]),
                    "fields": [{"name": "fresh", "new": "1", "add": True}],
                }
            ]
        },
        headers=TOKEN,
    )
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert result["errors"] == ["fresh: this field cannot be changed here"]
    assert "fresh" not in await _stored(scratch_db, kits["plain"])


async def test_the_fieldsets_of_a_model_order_and_name_the_document_page(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    made = await scratch_db["ioe_parts"].insert_one(
        {"name": "bolt", "weight": 3, "color": "red", "size": "m"}
    )
    client: AdminClient = await make_client()
    page = (await client.get(f"/c/ioe_parts/d/{made.inserted_id}")).text
    order = [
        page.index(f'data-field="{name}"')
        for name in ("color", "size", "weight", "name")
    ]
    assert order == sorted(order)
    headings = re.findall(r'class="doc-heading">([^<]+)<', page)
    assert headings == ["Looks", "Numbers", "Other"]


async def test_a_value_that_does_not_fit_is_said_next_to_the_field_as_data(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    kits: dict[str, Any],
) -> None:
    client: AdminClient = await make_client()
    result = await edit_inline(
        client, "ioe_kits", kits["plain"], {"pieces": "lots"}
    )
    assert result["status"] == "error"
    assert result["errors"] == ["pieces: not a valid number"]
    assert (await _stored(scratch_db, kits["plain"]))["pieces"] == 1


async def test_a_value_the_model_refuses_is_said_with_the_reason(
    make_client: Callable[..., Any], kits: dict[str, Any]
) -> None:
    client: AdminClient = await make_client()
    result = await edit_inline(
        client, "ioe_kits", kits["plain"], {"phase": "sleeping"}
    )
    assert result["status"] == "error"
    assert "phase" in result["errors"][0]


async def test_a_change_made_by_someone_else_is_a_conflict_not_a_page(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    kits: dict[str, Any],
) -> None:
    client: AdminClient = await make_client()
    page = (await client.get(f"/c/ioe_kits/d/{kits['plain']}")).text
    old = editable_fields(page)["title"]["data-old"]
    await scratch_db["ioe_kits"].update_one(
        {"_id": kits["plain"]}, {"$set": {"title": "theirs"}}
    )
    reply = await client.post(
        "/c/ioe_kits/inline",
        json={
            "documents": [
                {
                    "id": str(kits["plain"]),
                    "fields": [{"name": "title", "old": old, "new": "mine"}],
                }
            ]
        },
        headers=TOKEN,
    )
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("application/json")
    [result] = reply.json()["results"]
    assert result["status"] == "conflict"
    assert result["conflicts"] == [
        {"name": "title", "current": "theirs", "null": False}
    ]


async def test_a_save_in_place_to_a_collection_that_is_not_there_is_json(
    make_client: Callable[..., Any],
) -> None:
    client: AdminClient = await make_client()
    reply = await client.post(
        "/c/ioe_missing/inline",
        json={"documents": [{"id": "1", "fields": []}]},
        headers=TOKEN,
    )
    assert reply.status_code == 404
    assert reply.headers["content-type"].startswith("application/json")
    assert isinstance(reply.json()["error"], str)


async def test_a_new_document_that_the_database_refuses_comes_back_on_its_page(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    taken = ObjectId()
    await scratch_db["ioe_parts"].insert_one({"_id": taken, "name": "bolt"})
    client: AdminClient = await make_client()
    payload = json.dumps({"_id": {"$oid": str(taken)}, "name": "typed again"})
    reply = await client.post(
        "/c/ioe_parts/new/save",
        data={"mode": "json", "document": payload},
        headers=TOKEN,
    )
    assert reply.status_code == 400
    assert 'name="document"' in reply.text
    assert "typed again" in reply.text
    assert 'class="notice notice-danger"' in reply.text
    assert 'class="page-title"' not in reply.text
    assert await scratch_db["ioe_parts"].count_documents({}) == 1


async def test_a_new_document_that_is_not_json_comes_back_on_its_page(
    make_client: Callable[..., Any],
) -> None:
    client: AdminClient = await make_client()
    reply = await client.post(
        "/c/ioe_parts/new/save",
        data={"mode": "json", "document": "{broken"},
        headers=TOKEN,
    )
    assert reply.status_code == 400
    assert 'name="document"' in reply.text
    assert "{broken" in reply.text
    assert 'class="page-title"' not in reply.text


async def test_a_typed_new_document_the_model_refuses_keeps_its_typed_text(
    make_client: Callable[..., Any],
) -> None:
    client: AdminClient = await make_client()
    reply = await client.post(
        "/c/ioe_parts/new/save",
        data={"mode": "json", "document": '{"name":3}'},
        headers=TOKEN,
    )
    assert reply.status_code == 400
    assert '{"name":3}' in unescape.unescape(reply.text)


async def test_a_copy_still_starts_from_the_document_without_its_id(
    make_client: Callable[..., Any], kits: dict[str, Any]
) -> None:
    client: AdminClient = await make_client()
    page = (await client.get(f"/c/ioe_kits/new?copy={kits['full']}")).text
    assert "beta" in page
    assert '"_id"' not in page
    one = (await client.get(f"/c/ioe_kits/d/{kits['full']}")).text
    assert f"/c/ioe_kits/new?copy={kits['full']}" in one


async def test_a_deleted_row_of_the_table_has_no_pencil_and_a_live_one_has(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["ioe_bins"].insert_many(
        [
            {"name": "live", "_deleted_at": None},
            {"name": "gone", "_deleted_at": BORN},
        ]
    )
    client: AdminClient = await make_client()
    page = (await client.get("/c/ioe_bins?view=table&deleted=1")).text
    rows = [r for r in page.split("<tr") if "data-doc" in r]
    gone = [r for r in rows if "row-deleted" in r]
    live = [r for r in rows if "row-deleted" not in r]
    assert len(gone) == 1
    assert len(live) == 1
    assert "data-field=" not in gone[0]
    assert 'data-field="name"' in live[0]


async def test_a_table_cell_of_an_optional_field_carries_the_null_control_mark(
    make_client: Callable[..., Any], kits: dict[str, Any]
) -> None:
    client: AdminClient = await make_client()
    page = (await client.get("/c/ioe_kits?view=table")).text
    assert re.search(r'data-field="note"[^>]*data-nullable', page)
    assert not re.search(r'data-field="title"[^>]*data-nullable', page)
