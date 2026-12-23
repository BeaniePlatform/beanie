"""Feature tests for editing, creating, and deleting documents in ModelAdmin mode."""

from __future__ import annotations

import html as unescape
import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access import Mode
from beanie.platform.admin import ModelAdmin
from tests.support.admin import EMBEDDED_TOKEN, SessionClient
from tests.support.admin_flow import edit_inline, editable_fields
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = EMBEDDED_TOKEN


class AddressPart(BaseModel):
    city: str


class Item(Document):
    name: str
    price: float = Field(ge=0)
    kind: str = "tool"
    code: str = ""
    notes: str = ""
    address: AddressPart | None = None

    class Settings:
        name = "items"
        use_state_management = True


@pytest.fixture
async def world(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]]:
    await init_on(scratch_db, Item)
    await scratch_db["items"].insert_many(
        [
            {"name": "Anvil", "price": 30.0, "kind": "tool", "code": "A1"},
            {"name": "Apple", "price": 1.0, "kind": "food", "code": "F1"},
            {"name": "Bread", "price": 2.0, "kind": "food", "code": "F2"},
            {"name": "Stray", "price": 5.0, "kind": "tool", "old": True},
        ]
    )

    class ItemAdmin(ModelAdmin):
        exclude = [Item.notes]
        search_fields = [Item.name]

    async def start(
        admin: type[ModelAdmin] = ItemAdmin, mode: Mode | None = None
    ) -> SessionClient:
        return await make_embedded_client(
            {"mode": mode} if mode else None,
            models=[Item],
            registry={Item: admin},
        )

    return start, ItemAdmin, scratch_db


async def _stored(db: AsyncDatabase[Any], name: str) -> dict[str, Any]:
    doc = await db["items"].find_one({"name": name})
    assert doc is not None
    return doc


async def _page_of(client: SessionClient, doc: dict[str, Any]) -> str:
    page = await client.get(f"/c/items/d/{doc['_id']}")
    assert page.status_code == 200, page.text[:300]
    return page.text


async def _inline_raw(
    client: SessionClient, doc: dict[str, Any], name: str, old: str, new: str
) -> dict[str, Any]:
    """One field sent to the inline save as it is, whether the page offered it
    or not."""
    reply = await client.post(
        "/c/items/inline",
        json={
            "documents": [
                {
                    "id": str(doc["_id"]),
                    "fields": [{"name": name, "old": old, "new": new}],
                }
            ]
        },
        headers=TOKEN,
    )
    assert reply.status_code == 200, reply.text
    [result] = reply.json()["results"]
    return dict(result)


async def test_the_page_offers_the_fields_and_hides_the_excluded(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    page = await _page_of(client, await _stored(db, "Anvil"))
    assert {"name", "price", "code"} <= set(editable_fields(page))
    assert "A1" in page
    assert "notes" not in page


async def test_a_field_the_model_does_not_have_is_shown_without_a_pencil(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    page = await _page_of(client, await _stored(db, "Stray"))
    assert "old" in page
    assert "old" not in editable_fields(page)


async def test_the_page_offers_no_free_new_fields_in_the_model_mode(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    page = await _page_of(client, await _stored(db, "Anvil"))
    assert "new_name_" not in page
    assert "invented" not in editable_fields(page)


async def test_a_value_the_model_refuses_is_shown_with_a_message(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    doc = await _stored(db, "Anvil")
    refused = await edit_inline(client, "items", doc["_id"], {"price": "-5"})
    assert refused["status"] == "error"
    text = " ".join(refused["errors"])
    assert "price" in text
    assert "greater than or equal to 0" in text
    assert await _stored(db, "Anvil") == doc


async def test_a_good_change_is_saved(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    doc = await _stored(db, "Anvil")
    saved = await edit_inline(client, "items", doc["_id"], {"price": "35"})
    assert saved["status"] == "saved", saved
    assert (await _stored(db, "Anvil"))["price"] == 35


async def test_an_old_document_with_a_bad_field_refuses_an_edit_of_another_field(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    await db["items"].update_one({"name": "Anvil"}, {"$set": {"kind": 7}})
    client = await start()
    doc = await _stored(db, "Anvil")
    refused = await edit_inline(client, "items", doc["_id"], {"price": "31"})
    assert refused["status"] == "error"
    assert "kind" in " ".join(refused["errors"])


@pytest.mark.parametrize(
    "name, old, new",
    [
        ("invented", "", "1"),
        ("address.city", "", "X"),
        ("price", "30.0", "-1"),
        ("notes", "", "written"),
        ("_id", "x", "y"),
    ],
)
async def test_a_posted_change_beyond_the_page_is_refused(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
    name: str,
    old: str,
    new: str,
) -> None:
    start, _, db = world
    client = await start()
    doc = await _stored(db, "Anvil")
    result = await _inline_raw(client, doc, name, old, new)
    assert result["status"] == "error", result
    assert await _stored(db, "Anvil") == doc


async def test_a_role_that_may_not_change_has_no_pencils_and_is_refused(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start(mode=Mode.READ_ONLY)
    doc = await _stored(db, "Anvil")
    detail = await client.get(f"/c/items/d/{doc['_id']}")
    assert detail.status_code == 200
    assert editable_fields(detail.text) == {}
    assert (await client.get("/c/items/new")).status_code == 403
    refused = await client.post(
        "/c/items/inline",
        json={
            "documents": [
                {
                    "id": str(doc["_id"]),
                    "fields": [{"name": "price", "old": "30.0", "new": "1"}],
                }
            ]
        },
        headers=TOKEN,
    )
    assert refused.status_code == 403
    assert await _stored(db, "Anvil") == doc


async def test_a_role_without_delete_edits_but_does_not_delete(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start(mode=Mode.NO_DELETE)
    doc = await _stored(db, "Anvil")
    saved = await edit_inline(client, "items", doc["_id"], {"price": "31"})
    assert saved["status"] == "saved", saved
    assert (
        await client.get(f"/c/items/d/{doc['_id']}/delete")
    ).status_code == 403
    assert (
        await client.post(f"/c/items/d/{doc['_id']}/delete", headers=TOKEN)
    ).status_code == 403
    assert (
        await client.post(
            "/c/items/delete", data={"f": "kind|is|tool"}, headers=TOKEN
        )
    ).status_code == 403
    assert await db["items"].find_one({"name": "Anvil"}) is not None


async def test_a_role_that_may_delete_deletes_what_matches(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    response = await client.post(
        "/c/items/delete",
        data={"f": "name|is|Bread", "expected_count": "1"},
        headers=TOKEN,
    )
    assert response.status_code == 303
    assert await db["items"].find_one({"name": "Bread"}) is None
    assert await db["items"].find_one({"name": "Apple"}) is not None


async def test_a_new_document_must_be_one_the_model_accepts(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, *_ = world
    client = await start()
    bad = await client.post(
        "/c/items/new/save",
        data={
            "mode": "json",
            "document": json.dumps({"name": "Nail", "price": -3}),
        },
        headers=TOKEN,
    )
    assert bad.status_code == 400
    assert "price" in bad.text
    stray = await client.post(
        "/c/items/new/save",
        data={
            "mode": "json",
            "document": json.dumps({"name": "Nail", "price": 3, "zzz": 1}),
        },
        headers=TOKEN,
    )
    assert stray.status_code == 400
    assert "zzz" in stray.text


async def test_a_good_new_document_is_added(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    saved = await client.post(
        "/c/items/new/save",
        data={
            "mode": "json",
            "document": json.dumps({"name": "Nail", "price": 3}),
        },
        headers=TOKEN,
    )
    assert saved.status_code == 303
    assert (await _stored(db, "Nail"))["price"] == 3


async def test_a_forged_new_document_is_checked_again_on_save(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    saved = await client.post(
        "/c/items/new/save",
        data={
            "mode": "json",
            "document": json.dumps({"name": "Nail", "price": -3}),
        },
        headers=TOKEN,
    )
    assert saved.status_code == 400
    assert await db["items"].find_one({"name": "Nail"}) is None


async def test_fieldsets_order_the_page_and_give_it_headings(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world

    class Sets(ModelAdmin):
        exclude = [Item.notes]
        search_fields = [Item.name]
        fieldsets = [
            ("Pricing", {"fields": ["price", "kind"]}),
            ("Basics", {"fields": ["name"]}),
        ]

    client = await start(Sets)
    page = await _page_of(client, await _stored(db, "Anvil"))
    assert page.index("Pricing") < page.index("Basics")
    assert page.index('data-field="price"') < page.index('data-field="name"')
    assert page.index('data-field="price"') > page.index("Pricing")


async def test_new_document_accepts_excluded_fields_they_only_hide_the_form(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    payload = {"name": "Nail", "price": 3, "notes": "kept"}
    saved = await client.post(
        "/c/items/new/save",
        data={"mode": "json", "document": json.dumps(payload)},
        headers=TOKEN,
    )
    assert saved.status_code == 303
    row = await db["items"].find_one({"name": "Nail"})
    assert row is not None
    assert row["notes"] == "kept"


async def test_new_document_accepts_fields_outside_model_admin_fields_list(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world

    class NarrowAdmin(ModelAdmin):
        fields = [Item.name, Item.price]

    client = await start(NarrowAdmin)
    payload = {"name": "Bolt", "price": 4, "kind": "weapon"}
    saved = await client.post(
        "/c/items/new/save",
        data={"mode": "json", "document": json.dumps(payload)},
        headers=TOKEN,
    )
    assert saved.status_code == 303
    row = await db["items"].find_one({"name": "Bolt"})
    assert row is not None
    assert row["kind"] == "weapon"


async def test_an_edit_of_an_excluded_field_is_refused_in_place(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    client = await start()
    doc = await _stored(db, "Anvil")
    assert "notes" not in await _page_of(client, doc)
    refused = await _inline_raw(client, doc, "notes", "", "written")
    assert refused["status"] == "error", refused
    assert await _stored(db, "Anvil") == doc


def _prefill_of(page_text: str) -> dict[str, Any]:
    area = re.search(
        r'<textarea[^>]*name="document"[^>]*>(.*?)</textarea>', page_text, re.S
    )
    assert area is not None
    prefill = json.loads(unescape.unescape(area.group(1)))
    assert isinstance(prefill, dict)
    return prefill


async def test_copy_prefill_keeps_every_declared_field_and_warns(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    inserted = await db["items"].insert_one(
        {
            "name": "Hammer",
            "price": 12.0,
            "kind": "tool",
            "code": "SECRET-CODE",
            "notes": "PRIVATE-NOTE",
            "stale": True,
        }
    )
    client = await start()
    page = await client.get(f"/c/items/new?copy={inserted.inserted_id}")
    assert page.status_code == 200
    prefill = _prefill_of(page.text)
    assert prefill["name"] == "Hammer"
    assert prefill["code"] == "SECRET-CODE"
    assert prefill["notes"] == "PRIVATE-NOTE"
    assert "_id" not in prefill
    assert "stale" not in prefill
    warning = re.search(
        r'<div class="notice notice-warn"[^>]*>(.*?)</div>', page.text, re.S
    )
    assert warning is not None
    assert "notes" in warning.group(1)
    assert "included in the copy" in warning.group(1)

    class NarrowAdmin(ModelAdmin):
        fields = [Item.name, Item.price]

    narrow_client = await start(NarrowAdmin)
    narrow_page = await narrow_client.get(
        f"/c/items/new?copy={inserted.inserted_id}"
    )
    narrow_prefill = _prefill_of(narrow_page.text)
    assert set(narrow_prefill) == {"name", "price", "kind", "code", "notes"}
    assert "included in the copy" in narrow_page.text


async def test_a_copy_of_a_document_with_nothing_hidden_has_no_warning(
    world: tuple[Callable[..., Any], type[ModelAdmin], AsyncDatabase[Any]],
) -> None:
    start, _, db = world
    inserted = await db["items"].insert_one({"name": "Plain", "price": 1.0})

    class OpenAdmin(ModelAdmin):
        pass

    client = await start(OpenAdmin)
    page = await client.get(f"/c/items/new?copy={inserted.inserted_id}")
    assert page.status_code == 200
    assert "included in the copy" not in page.text
    blank = await client.get("/c/items/new")
    assert "included in the copy" not in blank.text


async def test_a_copy_with_an_excluded_required_field_is_a_valid_document(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    class Ticket(Document):
        title: str
        secret: str

        class Settings:
            name = "copy_tickets"

    class TicketAdmin(ModelAdmin):
        exclude = ["secret"]

    await init_on(scratch_db, Ticket)
    inserted = await scratch_db["copy_tickets"].insert_one(
        {"title": "a", "secret": "s"}
    )
    client: SessionClient = await make_embedded_client(
        None, models=[Ticket], registry={Ticket: TicketAdmin}
    )
    page = await client.get(f"/c/copy_tickets/new?copy={inserted.inserted_id}")
    prefill = _prefill_of(page.text)
    saved = await client.post(
        "/c/copy_tickets/new/save",
        data={"mode": "json", "document": json.dumps(prefill)},
        headers=TOKEN,
    )
    assert saved.status_code == 303
    assert (
        await scratch_db["copy_tickets"].count_documents({"secret": "s"}) == 2
    )
