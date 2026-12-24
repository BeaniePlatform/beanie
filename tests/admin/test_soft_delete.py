"""Feature tests for soft-delete pages, custom delete keys, permanent delete, and service wiring."""

from __future__ import annotations

import datetime as dt
import re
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
from tests.support.admin import KEY, AdminClient, with_edit_log_in_database
from tests.support.database import init_on

pytestmark = pytest.mark.feature


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """The panels of this module keep their edit log in the database."""
    return with_edit_log_in_database(make_client)


TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
GONE = dt.datetime(2026, 11, 20, 14, 2, tzinfo=dt.UTC)


class SoftNote(Document):
    text: str

    class Settings:
        use_soft_delete = True
        name = "sd_notes"


class PlainNote(Document):
    text: str

    class Settings:
        name = "sd_plain"


class KeyedNote(Document):
    text: str

    class Settings:
        name = "sdk_notes"
        use_soft_delete = True
        deleted_key = "gone"


class Crate(Document):
    label: str

    class Settings:
        use_soft_delete = True
        name = "admin_soft_crates"


@pytest.fixture
async def soft_panel(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[AdminClient, AsyncDatabase[Any]]:
    await init_on(scratch_db, SoftNote, PlainNote)
    await scratch_db["sd_notes"].insert_many(
        [
            {"text": "live-note", "_deleted_at": None},
            {"text": "gone-one", "_deleted_at": GONE},
            {"text": "gone-two", "_deleted_at": GONE},
        ]
    )
    await scratch_db["sd_plain"].insert_one({"text": "plain-note"})
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL, allow_hard_delete=True),
        models=[SoftNote, PlainNote],
    )
    return client, scratch_db


@pytest.fixture
async def keyed_panel(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[AdminClient, AsyncDatabase[Any]]:
    await init_on(scratch_db, KeyedNote)
    await scratch_db["sdk_notes"].insert_many(
        [
            {"text": "live-note", "gone": None},
            {"text": "gone-one", "gone": GONE},
        ]
    )
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL, allow_hard_delete=True),
        models=[KeyedNote],
    )
    return client, scratch_db


async def _id_of(
    db: AsyncDatabase[Any], text: str, collection: str = "sd_notes"
) -> str:
    row = await db[collection].find_one({"text": text})
    assert row is not None
    return str(row["_id"])


async def _posted(
    client: AdminClient, path: str, **data: Any
) -> httpx2.Response:
    return await client.post(path, data=data, headers=TOKEN)


async def _journal(db: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    return [
        e
        async for e in db[journal_collection(SERVICE_COLLECTION)].find(
            {"security": False}
        )
    ]


async def test_the_list_hides_deleted_documents_and_offers_a_switch(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = soft_panel
    page = (await client.get("/c/sd_notes")).text
    assert "live-note" in page
    assert "gone-one" not in page
    assert "Show deleted" in page


async def test_a_collection_without_soft_delete_has_no_switch(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = soft_panel
    page = (await client.get("/c/sd_plain")).text
    assert "plain-note" in page
    assert "Show deleted" not in page
    again = (await client.get("/c/sd_plain?deleted=1")).text
    assert "plain-note" in again
    assert "doc-deleted" not in again


async def test_the_switch_lists_deleted_documents_marked_as_deleted(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = soft_panel
    page = (await client.get("/c/sd_notes?deleted=1")).text
    assert "live-note" in page
    assert "gone-one" in page
    assert page.count("doc-deleted") >= 2
    assert 'data-deleted="1"' in page
    table = (await client.get("/c/sd_notes?deleted=1&view=table")).text
    assert "row-deleted" in table


async def test_a_deleted_document_opens_only_with_the_switch_on(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    gone = await _id_of(db, "gone-one")
    assert (await client.get(f"/c/sd_notes/d/{gone}")).status_code == 404
    page = (await client.get(f"/c/sd_notes/d/{gone}?deleted=1")).text
    assert "gone-one" in page
    assert "for good" in page
    assert "was deleted on" in page
    assert ">Edit<" not in page
    assert ">Duplicate<" not in page


async def test_the_deleted_mark_row_is_highlighted_by_its_stored_key(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    gone = await _id_of(db, "gone-one")
    page = (await client.get(f"/c/sd_notes/d/{gone}?deleted=1")).text
    marked = re.findall(
        r'class="doc-row fd fd-\d+ fd-deleted"[^>]*>(.*?)</div>', page, re.S
    )
    assert len(marked) == 1
    assert "_deleted_at" in marked[0]


async def test_a_live_page_does_not_highlight_the_empty_deleted_mark(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    live = await _id_of(db, "live-note")
    page = (await client.get(f"/c/sd_notes/d/{live}")).text
    assert "_deleted_at" in page
    assert "fd-deleted" not in page


async def test_a_live_document_has_one_delete_button(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    live = await _id_of(db, "live-note")
    page = (await client.get(f"/c/sd_notes/d/{live}")).text
    assert "Delete permanently" not in page
    assert "Delete" in page


async def test_a_deleted_document_has_the_same_delete_button(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    gone = await _id_of(db, "gone-one")
    page = (await client.get(f"/c/sd_notes/d/{gone}?deleted=1")).text
    assert f"/c/sd_notes/d/{gone}/delete" in page
    assert "?hard=1" not in page


async def test_the_window_of_a_live_document_offers_both_deletes(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    live = await _id_of(db, "live-note")
    page = (await client.get(f"/c/sd_notes/d/{live}/delete")).text
    assert "Mark as deleted" in page
    assert "marked as deleted" in page
    assert "Delete permanently" in page
    assert 'name="hard" value="0" checked' in page
    assert 'name="confirm_word"' in page
    plain = await _id_of(db, "plain-note", "sd_plain")
    other = (await client.get(f"/c/sd_plain/d/{plain}/delete")).text
    assert "cannot be undone" in other
    assert 'name="hard"' not in other
    assert "Mark as deleted" not in other


async def test_the_window_of_a_deleted_document_says_permanent(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    gone = await _id_of(db, "gone-one")
    page = (await client.get(f"/c/sd_notes/d/{gone}/delete")).text
    assert "Delete permanently" in page
    assert "cannot be undone" in page
    assert 'name="hard"' in page
    assert "Mark as deleted" not in page
    assert 'name="confirm"' in page


async def test_a_permanent_delete_asks_for_the_word_and_removes_the_row(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    gone = await _id_of(db, "gone-one")
    base = f"/c/sd_notes/d/{gone}/delete"
    refused = await _posted(client, base)
    assert refused.status_code == 400
    assert await db["sd_notes"].count_documents({"text": "gone-one"}) == 1
    done = await _posted(client, base, confirm="delete")
    assert done.status_code == 303
    assert await db["sd_notes"].count_documents({"text": "gone-one"}) == 0
    entries = await _journal(db)
    assert entries[-1]["action"] == "hard_delete"
    assert entries[-1]["detail"]["hard"] is True


async def test_a_live_document_can_be_deleted_permanently_at_once(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    live = await _id_of(db, "live-note")
    base = f"/c/sd_notes/d/{live}/delete"
    preset = (await client.get(base + "?hard=1")).text
    assert 'name="hard" value="1" checked' in preset
    refused = await _posted(client, base, hard="1")
    assert refused.status_code == 400
    wrong = await _posted(client, base, hard="1", confirm_word="nope")
    assert wrong.status_code == 400
    assert await db["sd_notes"].count_documents({"text": "live-note"}) == 1
    done = await _posted(client, base, hard="1", confirm_word="delete")
    assert done.status_code == 303
    assert await db["sd_notes"].count_documents({"text": "live-note"}) == 0
    assert (await _journal(db))[-1]["action"] == "hard_delete"


async def test_the_default_choice_only_marks_a_live_document(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    live = await _id_of(db, "live-note")
    done = await _posted(
        client, f"/c/sd_notes/d/{live}/delete", hard="0", confirm_word=""
    )
    assert done.status_code == 303
    row = await db["sd_notes"].find_one({"text": "live-note"})
    assert row is not None
    assert row["_deleted_at"] is not None
    entries = await _journal(db)
    assert entries[-1]["action"] == "delete"
    assert entries[-1]["detail"]["hard"] is False


async def test_the_permanent_choice_is_ignored_for_a_plain_model(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    plain = await _id_of(db, "plain-note", "sd_plain")
    done = await _posted(client, f"/c/sd_plain/d/{plain}/delete", hard="1")
    assert done.status_code == 303
    assert await db["sd_plain"].count_documents({}) == 0
    assert (await _journal(db))[-1]["action"] == "delete"


async def test_the_window_of_several_has_counts_for_both_choices(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    ids = [
        await _id_of(db, text)
        for text in ("gone-one", "gone-two", "live-note")
    ]
    page = await client.get(
        "/c/sd_notes/delete?" + "&".join(f"ids={i}" for i in ids)
    )
    assert page.status_code == 200
    assert "Mark as deleted" in page.text
    assert "1 live" in page.text
    assert "3 documents" in page.text
    assert 'name="confirm_word"' in page.text


async def test_permanent_delete_of_several_takes_live_and_deleted(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    ids = [
        await _id_of(db, text)
        for text in ("gone-one", "gone-two", "live-note")
    ]
    wrong = await _posted(
        client,
        "/c/sd_notes/delete",
        hard="1",
        ids=ids,
        confirm_word="3",
        expected_total="3",
    )
    assert wrong.status_code == 400
    assert await db["sd_notes"].count_documents({}) == 3
    done = await _posted(
        client,
        "/c/sd_notes/delete",
        hard="1",
        ids=ids,
        confirm_word="delete",
        expected_total="3",
    )
    assert done.status_code == 303
    assert await db["sd_notes"].count_documents({}) == 0
    entries = await _journal(db)
    assert entries[-1]["action"] == "hard_delete"
    assert entries[-1]["affected"] == 3


async def test_several_deleted_documents_only_have_the_permanent_window(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    ids = [await _id_of(db, text) for text in ("gone-one", "gone-two")]
    page = await client.get(
        "/c/sd_notes/delete?" + "&".join(f"ids={i}" for i in ids)
    )
    assert "Delete permanently 2 documents" in page.text
    assert "Mark as deleted" not in page.text
    refused = await _posted(
        client, "/c/sd_notes/delete", ids=ids, expected_count="2"
    )
    assert refused.status_code == 400
    done = await _posted(
        client,
        "/c/sd_notes/delete",
        ids=ids,
        confirm="delete",
        expected_count="2",
    )
    assert done.status_code == 303
    left = [d["text"] async for d in db["sd_notes"].find({})]
    assert left == ["live-note"]


async def test_a_usual_delete_of_several_marks_only_the_live_ones(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    ids = [await _id_of(db, text) for text in ("gone-one", "live-note")]
    done = await _posted(
        client, "/c/sd_notes/delete", ids=ids, hard="0", expected_live="1"
    )
    assert done.status_code == 303
    rows = {d["text"]: d async for d in db["sd_notes"].find({})}
    assert rows["live-note"]["_deleted_at"] is not None
    assert len(rows) == 3


async def test_a_usual_delete_of_two_live_ones_asks_for_the_count(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = soft_panel
    await db["sd_notes"].insert_one({"text": "live-two", "_deleted_at": None})
    ids = [await _id_of(db, text) for text in ("live-note", "live-two")]
    refused = await _posted(
        client, "/c/sd_notes/delete", ids=ids, hard="0", expected_live="2"
    )
    assert refused.status_code == 400
    done = await _posted(
        client,
        "/c/sd_notes/delete",
        ids=ids,
        hard="0",
        confirm_count="2",
        expected_live="2",
    )
    assert done.status_code == 303


async def test_the_side_list_counts_only_live_documents(
    soft_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = soft_panel
    page = (await client.get("/")).text
    nav = page.split('aria-label="Collections"')[1].split("</nav>")[0]
    assert re.search(
        r'<span class="nav-name">sd_notes</span>\s*<span class="nav-count"[^>]*>1</span>',
        nav,
    )
    assert re.search(
        r'<span class="nav-name">sd_plain</span>\s*<span class="nav-count"[^>]*>1</span>',
        nav,
    )
    shown = (await client.get("/c/sd_notes?deleted=1")).text
    side = shown.split('aria-label="Collections"')[1].split("</nav>")[0]
    assert re.search(r'<span class="nav-count"[^>]*>1</span>', side)


async def test_the_list_hides_and_shows_the_rows_marked_under_the_key(
    keyed_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = keyed_panel
    page = (await client.get("/c/sdk_notes")).text
    assert "live-note" in page
    assert "gone-one" not in page
    shown = (await client.get("/c/sdk_notes?deleted=1")).text
    assert "gone-one" in shown
    assert shown.count("doc-deleted") >= 1


async def test_a_marked_document_is_highlighted_by_the_key_of_the_class(
    keyed_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = keyed_panel
    gone = await _id_of(db, "gone-one", "sdk_notes")
    assert (await client.get(f"/c/sdk_notes/d/{gone}")).status_code == 404
    page = (await client.get(f"/c/sdk_notes/d/{gone}?deleted=1")).text
    assert "was deleted on" in page
    marked = re.findall(
        r'class="doc-row fd fd-\d+ fd-deleted"[^>]*>(.*?)</div>', page, re.S
    )
    assert len(marked) == 1
    assert '<span class="mono">gone</span> is cleared' in page


async def test_the_delete_of_a_live_document_marks_it_under_the_key(
    keyed_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = keyed_panel
    live = await _id_of(db, "live-note", "sdk_notes")
    response = await _posted(client, f"/c/sdk_notes/d/{live}/delete")
    assert response.status_code < 400
    row = await db["sdk_notes"].find_one({"text": "live-note"})
    assert row is not None
    assert row["gone"] is not None
    assert "_deleted_at" not in row


async def test_the_list_page_names_the_key_of_the_class(
    keyed_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = keyed_panel
    page = (await client.get("/c/sdk_notes")).text
    assert 'deleted by marking <span class="mono">gone</span>' in page
    assert "_deleted_at" not in page


async def test_the_service_of_the_panel_marks_instead_of_removing(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, Crate)
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[Crate],
    )
    service = await client.app.state.admin.ensure(None)
    await Crate(label="alpha").insert()
    await Crate(label="beta").insert()
    assert "admin_soft_crates" in service.soft_delete
    await service.delete("admin_soft_crates", {"label": "alpha"})
    row = await scratch_db["admin_soft_crates"].find_one({"label": "alpha"})
    assert row is not None
    assert row["_deleted_at"] is not None
    page = await service.find("admin_soft_crates", {})
    assert [item["label"] for item in page.documents] == ["beta"]
