"""Feature tests for copies, the delete window count and the answers of the inline save."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.access import Mode
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, AdminClient
from tests.support.admin_flow import edit_inline, editable_fields
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
MAX_AFFECTED = 1000
STAMP = dt.datetime(2026, 11, 20, tzinfo=dt.UTC)


class Note(Document):
    title: str = ""
    note: str = ""

    class Settings:
        name = "notes"


class Memo(Document):
    text: str

    class Settings:
        name = "edge_memos"
        use_soft_delete = True


class QuirksRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "quirks"


class ThingsRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "things"


MODELS: tuple[type[Document], ...] = (
    Memo,
    Note,
    QuirksRow,
    ThingsRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _posted(
    client: AdminClient, path: str, **data: Any
) -> httpx2.Response:
    return await client.post(path, data=data, headers=TOKEN)


# --------------------------------------------------------------- BEANI-1433


async def _memo_panel(
    make_client: Callable[..., Any],
    db: AsyncDatabase[Any],
    *,
    live: int,
    gone: int,
) -> AdminClient:
    await init_on(db, Memo)
    await db["edge_memos"].insert_many(
        [{"text": f"live note {i}", "_deleted_at": None} for i in range(live)]
    )
    if gone:
        await db["edge_memos"].insert_many(
            [
                {"text": f"old note {i}", "_deleted_at": STAMP}
                for i in range(gone)
            ]
        )
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL, allow_hard_delete=True),
        models=[Memo],
    )
    return client


async def test_old_deleted_documents_do_not_hide_the_confirm_of_a_soft_delete(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await _memo_panel(
        make_client, scratch_db, live=3, gone=MAX_AFFECTED
    )
    page = (await client.get("/c/edge_memos/delete?f=text|contains|e")).text
    assert "most one write may change" not in page
    assert 'id="delete-form"' in page
    assert "Mark as deleted" in page
    response = await _posted(
        client,
        "/c/edge_memos/delete",
        f="text|contains|e",
        confirm_count="3",
        hard="0",
        expected_live="3",
    )
    assert response.status_code == 303
    assert (
        await scratch_db["edge_memos"].count_documents({"_deleted_at": None})
        == 0
    )
    assert (
        await scratch_db["edge_memos"].count_documents({}) == 3 + MAX_AFFECTED
    )


async def test_a_permanent_delete_still_counts_the_deleted_documents(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await _memo_panel(
        make_client, scratch_db, live=3, gone=MAX_AFFECTED
    )
    page = (
        await client.get("/c/edge_memos/delete?f=text|contains|e&hard=1")
    ).text
    assert "most one write may change" in page
    assert 'id="delete-form"' not in page


async def test_exactly_the_limit_of_live_documents_still_has_the_confirm(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await _memo_panel(
        make_client, scratch_db, live=MAX_AFFECTED, gone=0
    )
    page = (await client.get("/c/edge_memos/delete?f=text|contains|e")).text
    assert "most one write may change" not in page
    assert 'id="delete-form"' in page


async def test_a_filter_that_matches_nothing_has_no_confirm(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await _memo_panel(make_client, scratch_db, live=2, gone=0)
    page = (await client.get("/c/edge_memos/delete?f=text|is|nothing")).text
    assert 'id="delete-form"' not in page


async def test_more_live_documents_than_the_limit_still_hide_the_confirm(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await _memo_panel(
        make_client, scratch_db, live=MAX_AFFECTED + 1, gone=0
    )
    page = (await client.get("/c/edge_memos/delete?f=text|contains|e")).text
    assert "most one write may change" in page
    assert 'id="delete-form"' not in page


# --------------------------------------------------------------- BEANI-1430


async def test_a_real_edit_of_a_crlf_text_is_stored_with_normalized_line_endings(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await init_on(scratch_db, Note)
    await scratch_db["notes"].insert_one(
        {"title": "a", "note": "line1\r\nline2"}
    )
    row = await scratch_db["notes"].find_one({})
    assert row is not None
    client = await make_client(models=[Note])
    saved = await edit_inline(
        client, "notes", row["_id"], {"note": "line1\r\nline2\r\nline3"}
    )
    assert saved["status"] == "saved", saved
    stored = await scratch_db["notes"].find_one({})
    assert stored is not None
    assert stored["note"] == "line1\nline2\nline3"


async def test_a_text_that_starts_with_a_newline_survives_the_editor(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["notes"].insert_one({"title": "a", "note": "\nabc"})
    row = await scratch_db["notes"].find_one({})
    assert row is not None
    client = await make_client()
    page = await client.get(f"/c/notes/d/{row['_id']}")
    assert editable_fields(page.text)["note"]["data-old"] == "\nabc"
    saved = await edit_inline(client, "notes", row["_id"], {"note": "\nabd"})
    assert saved["status"] == "saved", saved
    stored = await scratch_db["notes"].find_one({})
    assert stored is not None
    assert stored["note"] == "\nabd"


# --------------------------------------------------------------- BEANI-1444


async def test_an_unknown_collection_is_refused_with_json_on_the_inline_save(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    reply = await client.post(
        "/c/nothing_here/inline",
        json={"documents": [{"id": "1", "fields": []}]},
        headers=TOKEN,
    )
    assert reply.status_code == 404
    assert reply.headers["content-type"].startswith("application/json")
    assert "nothing_here" in reply.json()["error"]


async def test_a_read_only_panel_refuses_the_inline_save_with_json(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["things"].insert_one({"kind": "a"})
    client = await make_client(AdminConfig(key=KEY, mode=Mode.READ_ONLY))
    reply = await client.post(
        "/c/things/inline",
        json={"documents": [{"id": "1", "fields": []}]},
        headers=TOKEN,
    )
    assert reply.status_code == 403
    assert reply.headers["content-type"].startswith("application/json")
    assert "error" in reply.json()


async def test_a_refused_right_has_one_sentence_on_every_page(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["things"].insert_one({"kind": "a"})
    row = await scratch_db["things"].find_one({})
    assert row is not None
    client = await make_client(AdminConfig(key=KEY, mode=Mode.READ_ONLY))
    sentence = (
        "Change is not among the rights you hold on 'things'. "
        "Your rights here: Export, History, Query, View. "
        "Ask for the missing right."
    )
    page = await client.get(f"/c/things/d/{row['_id']}/delete")
    assert page.status_code == 403
    inline = await client.post(
        "/c/things/inline",
        json={"documents": [{"id": "1", "fields": []}]},
        headers=TOKEN,
    )
    assert inline.json()["error"] == sentence


async def test_a_collection_named_inline_still_gets_the_html_page(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    reply = await client.get("/c/inline")
    assert reply.status_code == 404
    assert reply.headers["content-type"].startswith("text/html")


async def test_an_ordinary_page_of_an_unknown_collection_is_still_html(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    reply = await client.get("/c/nothing_here")
    assert reply.status_code == 404
    assert reply.headers["content-type"].startswith("text/html")


async def test_a_field_entry_that_is_not_an_object_is_an_error_not_a_crash(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["quirks"].insert_one({"": "empty name", "kind": "a"})
    row = await scratch_db["quirks"].find_one({"kind": "a"})
    assert row is not None
    client = await make_client()
    reply = await client.post(
        "/c/quirks/inline",
        json={"documents": [{"id": str(row["_id"]), "fields": ["oops"]}]},
        headers=TOKEN,
    )
    assert reply.status_code == 200
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert any("must be an object" in text for text in result["errors"])
    assert await scratch_db["quirks"].find_one({"kind": "a"}) == row


async def test_a_permanent_delete_the_server_does_not_allow_has_no_confirm(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await init_on(scratch_db, Memo)
    await scratch_db["edge_memos"].insert_one(
        {"text": "old note", "_deleted_at": STAMP}
    )
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL), models=[Memo]
    )
    page = (
        await client.get("/c/edge_memos/delete?f=text|contains|e&hard=1")
    ).text
    assert "allow_hard_delete" in page
    assert 'id="delete-form"' not in page
