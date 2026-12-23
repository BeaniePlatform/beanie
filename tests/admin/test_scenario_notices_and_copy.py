"""Input the panel meets on a page: a copy with a hidden field, a model saved whole, and input that does not parse."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.admin import AdminConfig, ModelAdmin
from tests.support.admin import KEY
from tests.support.admin_flow import (
    TOKEN,
    add_document,
    copy_text,
    edit_inline,
    inline_edit,
    notice_of,
)
from tests.support.database import init_on

pytestmark = pytest.mark.scenario


class Item(Document):
    name: str
    price: int = 0
    secret_note: str = ""

    class Settings:
        name = "nc_items"
        use_state_management = True


class ItemAdmin(ModelAdmin):
    exclude = ["secret_note"]


class BareNote(Document):
    title: str

    class Settings:
        name = "nc_bare_notes"


class Article(Document):
    title: str
    views: int = 0

    class Settings:
        name = "nc_articles"
        use_state_management = True


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    models = (Item, BareNote, Article)
    await init_on(scratch_db, *models, skip_indexes=True)
    return models


async def test_adm_04_a_copy_keeps_every_declared_field_and_says_so(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(registry={Item: ItemAdmin})
    await scratch_db["nc_items"].insert_one(
        {"name": "Anvil", "price": 30, "secret_note": "x"}
    )
    original = await scratch_db["nc_items"].find_one({})
    assert original is not None

    page = await client.get(f"/c/nc_items/new?copy={original['_id']}")
    assert page.status_code == 200
    warning = notice_of(page.text)
    assert "secret_note" in warning
    assert "included in the copy" in warning
    prefilled = json.loads(
        await copy_text(client, "nc_items", original["_id"])
    )
    assert prefilled == {"name": "Anvil", "price": 30, "secret_note": "x"}

    saved = await add_document(client, "nc_items", json.dumps(prefilled))
    assert saved.status_code == 303
    rows = [row async for row in scratch_db["nc_items"].find()]
    assert len(rows) == 2
    (second,) = [row for row in rows if row["_id"] != original["_id"]]
    assert (second["name"], second["price"], second["secret_note"]) == (
        "Anvil",
        30,
        "x",
    )
    assert (
        await scratch_db["nc_items"].find_one({"_id": original["_id"]})
        == original
    )


async def test_adm_25_a_model_without_state_management_is_browsed_added_edited_and_deleted(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    assert (await client.get("/c/nc_bare_notes")).status_code == 200
    saved = await add_document(client, "nc_bare_notes", '{"title": "first"}')
    assert saved.status_code == 303
    row = await scratch_db["nc_bare_notes"].find_one({})
    assert row is not None
    listed = await client.get("/c/nc_bare_notes")
    assert "first" in listed.text

    # the document is written whole with save(), so the inline edit is saved
    changed = await edit_inline(
        client, "nc_bare_notes", row["_id"], {"title": "second"}
    )
    assert changed["status"] == "saved", changed
    assert changed["values"]["title"]["old"] == "second"
    assert changed["values"]["title"]["null"] is False
    assert changed["values"]["title"]["text"] == "second"
    assert changed["values"]["title"]["kind"] == "string"
    stored = await scratch_db["nc_bare_notes"].find_one({"_id": row["_id"]})
    assert stored == {"_id": row["_id"], "title": "second"}

    removed = await client.post(
        "/c/nc_bare_notes/delete",
        data={
            "f": "title|is|second",
            "confirm_count": "1",
            "hard": "1",
            "expected_count": "1",
        },
        headers=TOKEN,
    )
    assert removed.status_code == 303, notice_of(removed.text)
    assert await scratch_db["nc_bare_notes"].count_documents({}) == 0


async def test_adm_55_input_that_cannot_be_used_is_told_and_nothing_is_written(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(registry={Item: ItemAdmin})
    await scratch_db["nc_items"].insert_one(
        {"name": "Anvil", "price": 30, "secret_note": "x"}
    )
    before = [row async for row in scratch_db["nc_items"].find()]
    (row,) = before

    # a new document that does not parse or fit the model: 400 with the reason
    for text, reason in (
        ("{oops", "the text is not JSON"),
        ('{"name": "a", "bogus": 1}', "bogus: the model has no such field"),
        ('{"name": "a", "$bad": 1}', "a field name cannot start with $"),
        (
            '{"name": "a", "price": "abc"}',
            "price: Input should be a valid integer",
        ),
        ('{"name": "a", "_id": 5}', "_id: Value error"),
    ):
        saved = await client.post(
            "/c/nc_items/new/save",
            data={"mode": "json", "document": text},
            headers=TOKEN,
        )
        assert saved.status_code == 400, text
        assert reason in notice_of(saved.text), text

    # an edit in place answers 200 and says, field by field, what was refused
    wrong_number = await edit_inline(
        client, "nc_items", row["_id"], {"price": "abc"}
    )
    assert wrong_number["status"] == "error"
    assert wrong_number["errors"] == ["price: not a valid number"]
    for name in ("bogus", "$bad", "_id", "secret_note"):
        refused = await inline_edit(
            client, "nc_items", row["_id"], name, "", "5"
        )
        assert refused["status"] == "error", name
        assert refused["errors"] == [
            f"{name}: this field cannot be changed here"
        ]

    # a list that cannot be read as asked is shown with a notice, status 200
    for address, said in (
        (
            "/c/nc_items?f=price|is|99999999999999999999",
            "too large for an integer field",
        ),
        ("/c/nc_items?sort=ghost", "cannot sort by 'ghost'"),
        ("/c/nc_items?f=name|bogus|1", "unknown operator 'bogus'"),
    ):
        answer = await client.get(address)
        assert answer.status_code == 200, address
        assert said in notice_of(answer.text), address
    assert [row async for row in scratch_db["nc_items"].find()] == before


async def test_adm_58_a_pattern_that_is_no_regular_expression_is_searched_as_text_or_told(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    class ArticleAdmin(ModelAdmin):
        search_fields = ["title"]

    client = await make_client(
        AdminConfig(key=KEY, max_time_ms=500), registry={Article: ArticleAdmin}
    )
    await scratch_db["nc_articles"].insert_many(
        [{"title": "a" * 40 + "!"}, {"title": "plain"}]
    )

    # search and the "contains" condition take the text as it is
    for address in (
        "/c/nc_articles?q=[unclosed(regex.*",
        "/c/nc_articles?f=title|contains|[bad(",
    ):
        answer = await client.get(address)
        assert answer.status_code == 200, address
        assert "0 matching" in answer.text, address
        assert "refused the request" not in answer.text, address
    literal = await client.get("/c/nc_articles?f=title|contains|plain")
    assert "1 matching" in literal.text

    # a raw filter goes to the database as written: its refusal is a notice
    broken = await client.get(
        "/c/nc_articles",
        params={"raw": json.dumps({"title": {"$regex": "[bad("}})},
    )
    assert broken.status_code == 200
    assert "the database refused the request" in notice_of(broken.text)
    assert "Look at the log of the database" in notice_of(broken.text)

    # a pattern that backtracks for ever still answers: the database bounds it
    started = time.monotonic()
    slow = await client.get(
        "/c/nc_articles",
        params={"raw": json.dumps({"title": {"$regex": "(a+)+$"}})},
    )
    assert slow.status_code == 200
    assert time.monotonic() - started < 5
