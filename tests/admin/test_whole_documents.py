"""Feature tests: the pages that change, copy or delete a document read it whole."""

from __future__ import annotations

import datetime as dt
import html as unescape
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY
from tests.support.admin_flow import edit_inline, editable_fields
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
LONG = "abcdefghij" * 500  # 5000 characters, past the 2000 of a page
HUGE = "z" * 300_000  # past the 256 KB of one answer


class Note(Document):
    body: str = ""
    status: str = ""

    class Settings:
        name = "notes"


class Bag(Document):
    parts: list[str] = []

    class Settings:
        name = "bags"


async def _stored(db: AsyncDatabase[Any], body: str) -> Any:
    await init_on(db, Note)
    found = await db["notes"].insert_one({"body": body, "status": "open"})
    return found.inserted_id


async def test_an_editor_holds_a_long_text_whole_on_every_page(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, LONG)
    client = await make_client(models=[Note])
    for path in (
        f"/c/notes/d/{doc_id}",
        "/c/notes?view=table",
        "/c/notes?view=list",
        "/c/notes?view=json",
    ):
        page = await client.get(path)
        assert page.status_code == 200, path
        assert editable_fields(page.text)["body"]["data-old"] == LONG, path
        assert "more characters" in page.text, path
        assert "response limit" not in page.text, path


async def test_saving_another_field_keeps_the_long_text(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, LONG)
    client = await make_client(models=[Note])
    saved = await edit_inline(client, "notes", doc_id, {"status": "closed"})
    assert saved["status"] == "saved", saved
    assert await scratch_db["notes"].find_one({"_id": doc_id}) == {
        "_id": doc_id,
        "body": LONG,
        "status": "closed",
    }


async def test_the_long_text_itself_is_saved_whole(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, LONG)
    client = await make_client(models=[Note])
    saved = await edit_inline(client, "notes", doc_id, {"body": LONG + "!"})
    assert saved["status"] == "saved", saved
    stored = await scratch_db["notes"].find_one({"_id": doc_id})
    assert stored is not None
    assert stored["body"] == LONG + "!"


async def test_a_copy_carries_the_long_text_whole(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, LONG)
    client = await make_client(models=[Note])
    page = await client.get(f"/c/notes/new?copy={doc_id}")
    assert page.status_code == 200
    assert LONG in unescape.unescape(page.text)


async def test_a_document_over_the_answer_limit_has_no_editor_and_no_save(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, HUGE)
    client = await make_client(models=[Note])
    for path in (
        f"/c/notes/d/{doc_id}",
        "/c/notes?view=table",
        "/c/notes?view=list",
    ):
        page = await client.get(path)
        assert page.status_code == 200, path
        assert editable_fields(page.text) == {}, path
        text = unescape.unescape(page.text)
        assert "larger than the response limit (256000 bytes)" in text, path
        assert "write by query" in text, path
    saved = await client.post(
        "/c/notes/inline",
        json={
            "documents": [
                {
                    "id": str(doc_id),
                    "fields": [{"name": "status", "old": "open", "new": "x"}],
                }
            ]
        },
        headers=TOKEN,
    )
    [result] = saved.json()["results"]
    assert result["status"] == "error"
    assert "larger than the response limit" in result["errors"][0]
    assert "256000" in result["errors"][0]


async def test_the_page_of_a_document_shortens_a_long_text_where_it_is_read(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, LONG)
    client = await make_client(models=[Note])
    page = await client.get(f"/c/notes/d/{doc_id}")
    assert page.status_code == 200
    assert "more characters" in page.text


async def test_a_reference_peek_shortens_a_long_text(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, LONG)
    client = await make_client(models=[Note])
    page = await client.get(f"/c/notes/d/{doc_id}/peek")
    assert page.status_code == 200
    assert "more characters" in page.text
    assert LONG not in unescape.unescape(page.text)


async def test_a_nested_value_page_shortens_a_long_text(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    found = await scratch_db["raw"].insert_one({"nest": {"text": LONG}})
    client = await make_client()
    page = await client.get(f"/c/raw/d/{found.inserted_id}/in?path=nest")
    assert page.status_code == 200
    assert "more characters" in page.text
    assert LONG not in unescape.unescape(page.text)


async def test_a_copy_of_a_document_over_the_limit_is_refused_with_a_hint(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, HUGE)
    client = await make_client(models=[Note])
    page = await client.get(f"/c/notes/new?copy={doc_id}")
    assert page.status_code == 400
    assert "larger than the response limit" in page.text
    assert 'name="document"' in page.text
    assert 'class="page-title"' not in page.text


async def test_an_inline_edit_of_a_document_over_the_limit_is_refused(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, HUGE)
    client = await make_client(models=[Note])
    reply = await client.post(
        "/c/notes/inline",
        json={
            "documents": [
                {
                    "id": str(doc_id),
                    "fields": [{"name": "status", "value": "x"}],
                }
            ]
        },
        headers=TOKEN,
    )
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert "larger than the response limit" in result["errors"][0]


async def test_a_document_over_the_limit_can_still_be_deleted_one_at_a_time(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    doc_id = await _stored(scratch_db, HUGE)
    client = await make_client(models=[Note])
    page = await client.get(f"/c/notes/d/{doc_id}/delete")
    assert page.status_code == 200
    done = await client.post(f"/c/notes/d/{doc_id}/delete", headers=TOKEN)
    assert done.status_code == 303
    assert await scratch_db["notes"].count_documents({}) == 0


class BigNote(Document):
    text: str = ""

    class Settings:
        name = "big_notes"
        use_soft_delete = True


class RawRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "raw"


MODELS: tuple[type[Document], ...] = (
    BigNote,
    Note,
    RawRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def test_a_deleted_document_over_the_limit_can_be_brought_back(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await init_on(scratch_db, BigNote)
    found = await scratch_db["big_notes"].insert_one(
        {"text": HUGE, "_deleted_at": dt.datetime(2026, 11, 1, tzinfo=dt.UTC)}
    )
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL), models=[BigNote]
    )
    done = await client.post(
        f"/c/big_notes/d/{found.inserted_id}/restore", headers=TOKEN
    )
    assert done.status_code == 303
    stored = await scratch_db["big_notes"].find_one({})
    assert stored is not None
    assert stored["_deleted_at"] is None


async def test_an_editor_of_a_list_holds_a_long_text_inside_it_whole(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await init_on(scratch_db, Bag)
    found = await scratch_db["bags"].insert_one({"parts": ["short", LONG]})
    client = await make_client(models=[Bag])
    page = await client.get(f"/c/bags/d/{found.inserted_id}")
    assert page.status_code == 200
    assert LONG in editable_fields(page.text)["parts"]["data-old"]
