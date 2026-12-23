"""Feature tests for native <dialog> + HTMX delete, soft-delete, restore, and bulk actions."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

import httpx2
import pytest
from bson import ObjectId
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import Delete, before_event
from beanie.platform.access import Mode
from beanie.platform.admin import ActionContext, AdminConfig, ModelAdmin
from beanie.platform.admin._action_pages import MAX_SELECTED
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    EMBEDDED_TOKEN,
    KEY,
    AdminClient,
    with_edit_log_in_database,
)
from tests.support.database import init_on

pytestmark = pytest.mark.feature


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """Keep the edit log in the database for admin tests in this module."""
    return with_edit_log_in_database(make_client)


TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
HTMX_DIALOG = {
    "X-CSRF-Token": csrf_token(KEY),
    "HX-Request": "true",
    "HX-Target": "admin-dialog-body",
}
HTMX_INLINE = {
    "X-CSRF-Token": csrf_token(KEY),
    "HX-Request": "true",
}
EMBEDDED_HTMX_DIALOG = {
    **EMBEDDED_TOKEN,
    "HX-Request": "true",
    "HX-Target": "admin-dialog-body",
}
GONE_AT = dt.datetime(2026, 11, 20, 14, 2, tzinfo=dt.UTC)


class Ticket(Document):
    title: str
    status: str = "open"

    class Settings:
        name = "dialog_tickets"


class SoftTicket(Document):
    title: str
    status: str = "open"

    class Settings:
        name = "dialog_soft_tickets"
        use_soft_delete = True


class GuardedTicket(Document):
    title: str

    @before_event(Delete)
    def block_delete(self) -> None:
        raise RuntimeError("locked by hook")

    class Settings:
        name = "dialog_guarded_tickets"


class Widget(Document):
    label: str
    archived: bool = False

    class Settings:
        name = "dialog_widgets"


@dataclass(frozen=True)
class AffectedResult:
    """Action outcome exposing an explicit affected document count."""

    affected: int


class _TagCollector(HTMLParser):
    def __init__(self, target_tag: str) -> None:
        super().__init__()
        self.target_tag = target_tag
        self.matches: list[dict[str, str | None]] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == self.target_tag:
            self.matches.append(dict(attrs))


def _find_tags(html: str, tag: str) -> list[dict[str, str | None]]:
    parser = _TagCollector(tag)
    parser.feed(html)
    return parser.matches


def _tag_by_id(html: str, tag: str, elem_id: str) -> dict[str, str | None]:
    found = [t for t in _find_tags(html, tag) if t.get("id") == elem_id]
    assert found, f"Expected <{tag} id={elem_id!r}> in HTML"
    return found[0]


def _triggers(response: httpx2.Response) -> dict[str, Any]:
    raw = response.headers.get("hx-trigger")
    assert raw is not None, (
        f"Expected HX-Trigger header, got {dict(response.headers)}"
    )
    parsed = json.loads(raw)
    assert isinstance(parsed, dict)
    return parsed


def _assert_dialog_error(
    response: httpx2.Response, status: int, *expected_texts: str
) -> None:
    assert response.status_code == status
    assert "<!doctype html>" not in response.text.lower()
    assert 'role="alert"' in response.text
    assert "data-dialog-close" in response.text
    for text in expected_texts:
        assert text in response.text, f"Expected {text!r} in:\n{response.text}"


def _assert_toast_error(
    response: httpx2.Response, status: int, *expected_texts: str
) -> None:
    assert response.status_code == status
    assert "<!doctype html>" not in response.text.lower()
    assert response.headers.get("hx-reswap") == "none"
    toast = _triggers(response)["admin:toast"]
    assert toast["tone"] == "danger"
    message = toast["message"]
    assert isinstance(message, str)
    assert message.strip()
    for text in expected_texts:
        assert text.lower() in message.lower(), (
            f"Expected {text!r} in toast message {message!r}"
        )


async def _id_of(
    db: AsyncDatabase[Any], collection: str, field: str, value: str
) -> str:
    row = await db[collection].find_one({field: value})
    assert row is not None
    return str(row["_id"])


@pytest.fixture
async def ticket_panel(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[AdminClient, AsyncDatabase[Any]]:
    await init_on(scratch_db, Ticket, SoftTicket)
    await scratch_db["dialog_tickets"].insert_many(
        [
            {"title": "alpha", "status": "open"},
            {"title": "beta", "status": "open"},
            {"title": "gamma", "status": "closed"},
        ]
    )
    await scratch_db["dialog_soft_tickets"].insert_many(
        [
            {"title": "live-one", "status": "open", "_deleted_at": None},
            {"title": "live-two", "status": "open", "_deleted_at": None},
            {"title": "gone-one", "status": "closed", "_deleted_at": GONE_AT},
        ]
    )
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL, allow_hard_delete=True),
        models=[Ticket, SoftTicket],
    )
    return client, scratch_db


@pytest.fixture
async def widget_world(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> tuple[Callable[..., Any], AsyncDatabase[Any]]:
    await init_on(scratch_db, Widget)
    await scratch_db["dialog_widgets"].insert_many(
        [
            {"label": "bolt", "archived": False},
            {"label": "nut", "archived": False},
            {"label": "washer", "archived": False},
        ]
    )

    async def archive_widgets(context: ActionContext) -> AffectedResult:
        """Archive selected widgets."""
        await context.model.find({"_id": {"$in": context.ids}}).update(
            {"$set": {"archived": True}}
        )
        return AffectedResult(len(context.ids))

    def fail_widgets(context: ActionContext) -> None:
        raise RuntimeError("boom")

    class WidgetAdmin(ModelAdmin):
        actions = [archive_widgets, fail_widgets]

    async def start(mode: Mode = Mode.FULL, **options: Any) -> Any:
        return await make_embedded_client(
            config_options={"mode": mode},
            models=[Widget],
            registry={Widget: WidgetAdmin},
            **options,
        )

    return start, scratch_db


# ------------------------------------------------------------ shell & wiring


async def test_base_template_includes_dialog_and_toast_stack(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = ticket_panel
    page = (await client.get("/c/dialog_tickets")).text
    dialog = _tag_by_id(page, "dialog", "admin-dialog")
    assert dialog.get("id") == "admin-dialog"
    _tag_by_id(page, "div", "admin-dialog-body")
    toast_stack = _tag_by_id(page, "div", "toast-stack")
    assert toast_stack.get("aria-live") == "polite"


async def test_documents_page_wires_delete_and_bulk_actions_to_dialog(
    widget_world: tuple[Callable[..., Any], AsyncDatabase[Any]],
) -> None:
    start, _ = widget_world
    client = await start()

    for view in ("table", "list", "json"):
        page = (await client.get(f"/c/dialog_widgets?view={view}")).text
        sel_delete = _tag_by_id(page, "a", "sel-delete")
        assert sel_delete.get("data-pick") == "/c/dialog_widgets/delete"
        assert sel_delete.get("hx-get") == "/c/dialog_widgets/delete"
        assert sel_delete.get("hx-target") == "#admin-dialog-body"
        assert sel_delete.get("hx-swap") == "innerHTML"

        bulk_form = _tag_by_id(page, "form", "bulk")
        assert bulk_form.get("hx-post") == "/c/dialog_widgets/action"
        assert bulk_form.get("hx-target") == "#admin-dialog-body"
        assert bulk_form.get("hx-swap") == "innerHTML"

        row_deletes = [
            a
            for a in _find_tags(page, "a")
            if (a.get("href") or "").startswith("/c/dialog_widgets/d/")
            and (a.get("href") or "").endswith("/delete")
        ]
        assert len(row_deletes) == 3, f"Expected 3 row delete links in {view}"
        for link_tag in row_deletes:
            assert link_tag.get("hx-get") == link_tag.get("href")
            assert link_tag.get("hx-target") == "#admin-dialog-body"
            assert link_tag.get("hx-swap") == "innerHTML"

        assert "Delete what matches" not in page

    filtered = (await client.get("/c/dialog_widgets?f=label|is|bolt")).text
    assert "Delete what matches" in filtered
    match_links = [
        a
        for a in _find_tags(filtered, "a")
        if a.get("href") == "/c/dialog_widgets/delete?f=label%7Cis%7Cbolt"
    ]
    assert len(match_links) == 1
    assert match_links[0].get("hx-get") == match_links[0].get("href")
    assert match_links[0].get("hx-target") == "#admin-dialog-body"
    assert match_links[0].get("hx-swap") == "innerHTML"


async def test_document_page_wires_delete_to_dialog_and_restore_to_htmx(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    live_id = await _id_of(db, "dialog_soft_tickets", "title", "live-one")
    gone_id = await _id_of(db, "dialog_soft_tickets", "title", "gone-one")

    live_page = (await client.get(f"/c/dialog_soft_tickets/d/{live_id}")).text
    live_del_url = f"/c/dialog_soft_tickets/d/{live_id}/delete"
    live_del = [
        a for a in _find_tags(live_page, "a") if a.get("href") == live_del_url
    ]
    assert len(live_del) == 1
    assert live_del[0].get("hx-get") == live_del_url
    assert live_del[0].get("hx-target") == "#admin-dialog-body"
    assert live_del[0].get("hx-swap") == "innerHTML"

    gone_page = (
        await client.get(f"/c/dialog_soft_tickets/d/{gone_id}?deleted=1")
    ).text
    restore_url = f"/c/dialog_soft_tickets/d/{gone_id}/restore"
    restore_forms = [
        f
        for f in _find_tags(gone_page, "form")
        if f.get("action") == restore_url
    ]
    assert len(restore_forms) == 1
    assert restore_forms[0].get("hx-post") == restore_url
    assert restore_forms[0].get("hx-swap") == "none"

    gone_del_url = f"/c/dialog_soft_tickets/d/{gone_id}/delete"
    gone_del = [
        a for a in _find_tags(gone_page, "a") if a.get("href") == gone_del_url
    ]
    assert len(gone_del) == 1
    assert gone_del[0].get("hx-get") == gone_del_url
    assert gone_del[0].get("hx-target") == "#admin-dialog-body"
    assert gone_del[0].get("hx-swap") == "innerHTML"


# ----------------------------------------------------------- delete one HTMX


async def test_htmx_delete_one_dialog_fragment_and_success_plain(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    doc_id = await _id_of(db, "dialog_tickets", "title", "alpha")

    opened = await client.get(
        f"/c/dialog_tickets/d/{doc_id}/delete", headers=HTMX_DIALOG
    )
    assert opened.status_code == 200
    assert "<!doctype html>" not in opened.text.lower()
    del_form = _tag_by_id(opened.text, "form", "delete-form")
    assert del_form.get("hx-post") == f"/c/dialog_tickets/d/{doc_id}/delete"
    assert del_form.get("hx-target") == "#admin-dialog-body"
    assert del_form.get("hx-swap") == "innerHTML"
    assert "data-dialog-close" in opened.text

    done = await client.post(
        f"/c/dialog_tickets/d/{doc_id}/delete",
        data={},
        headers=HTMX_DIALOG,
    )
    assert done.status_code == 200
    assert done.headers.get("hx-reswap") == "none"
    triggers = _triggers(done)
    assert triggers.get("admin:close-dialog") is True
    toast = triggers["admin:toast"]
    assert toast["tone"] == "ok"
    assert "deleted" in toast["message"].lower()
    assert "undo_url" not in toast
    assert doc_id in triggers["admin:refresh-list"]["removed_ids"]
    assert await db["dialog_tickets"].find_one({"title": "alpha"}) is None


async def test_htmx_soft_delete_one_emits_undo_restore_toast_and_undo_restores(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    doc_id = await _id_of(db, "dialog_soft_tickets", "title", "live-one")

    deleted = await client.post(
        f"/c/dialog_soft_tickets/d/{doc_id}/delete",
        data={"hard": "0"},
        headers=HTMX_DIALOG,
    )
    assert deleted.status_code == 200
    assert deleted.headers.get("hx-reswap") == "none"
    triggers = _triggers(deleted)
    assert triggers.get("admin:close-dialog") is True
    toast = triggers["admin:toast"]
    assert toast["tone"] == "ok"
    assert "deleted" in toast["message"].lower()
    assert toast["undo_url"] == f"/c/dialog_soft_tickets/d/{doc_id}/restore"
    assert toast["undo_label"]
    assert doc_id in triggers["admin:refresh-list"]["removed_ids"]

    row = await db["dialog_soft_tickets"].find_one({"title": "live-one"})
    assert row is not None
    assert row["_deleted_at"] is not None

    restored = await client.post(
        toast["undo_url"], data={}, headers=HTMX_INLINE
    )
    assert restored.status_code == 200
    assert restored.headers.get("hx-reswap") == "none"
    r_triggers = _triggers(restored)
    assert r_triggers["admin:toast"]["tone"] == "ok"
    assert "restored" in r_triggers["admin:toast"]["message"].lower()
    assert r_triggers["admin:refresh-list"]["reload_page"] is True

    row_after = await db["dialog_soft_tickets"].find_one({"title": "live-one"})
    assert row_after is not None
    assert row_after["_deleted_at"] is None


async def test_htmx_soft_ticket_dialog_choice_hard_delete_and_forced_hard_delete(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    live_id = await _id_of(db, "dialog_soft_tickets", "title", "live-one")
    gone_id = await _id_of(db, "dialog_soft_tickets", "title", "gone-one")

    # Live soft-delete document: GET shows radio choice (mark vs permanent)
    live_get = await client.get(
        f"/c/dialog_soft_tickets/d/{live_id}/delete", headers=HTMX_DIALOG
    )
    assert live_get.status_code == 200
    assert "<!doctype html>" not in live_get.text.lower()
    form = _tag_by_id(live_get.text, "form", "delete-form")
    assert form.get("hx-post") == f"/c/dialog_soft_tickets/d/{live_id}/delete"
    assert form.get("hx-target") == "#admin-dialog-body"
    radios = [
        i
        for i in _find_tags(live_get.text, "input")
        if i.get("type") == "radio" and i.get("name") == "hard"
    ]
    assert {r.get("value") for r in radios} == {"0", "1"}
    assert "data-dialog-close" in live_get.text

    # Hard-delete live soft-delete document with confirm_word="delete"
    live_hard = await client.post(
        f"/c/dialog_soft_tickets/d/{live_id}/delete",
        data={"hard": "1", "confirm_word": "delete"},
        headers=HTMX_DIALOG,
    )
    assert live_hard.status_code == 200
    assert live_hard.headers.get("hx-reswap") == "none"
    triggers = _triggers(live_hard)
    assert triggers.get("admin:close-dialog") is True
    assert triggers["admin:toast"]["tone"] == "ok"
    assert "deleted" in triggers["admin:toast"]["message"].lower()
    assert "undo_url" not in triggers["admin:toast"]
    assert live_id in triggers["admin:refresh-list"]["removed_ids"]
    assert (
        await db["dialog_soft_tickets"].find_one({"title": "live-one"}) is None
    )

    # Already soft-deleted document: GET forces permanent delete (no radio choice)
    gone_get = await client.get(
        f"/c/dialog_soft_tickets/d/{gone_id}/delete", headers=HTMX_DIALOG
    )
    assert gone_get.status_code == 200
    assert "<!doctype html>" not in gone_get.text.lower()
    assert "Delete permanently" in gone_get.text
    gone_radios = [
        i
        for i in _find_tags(gone_get.text, "input")
        if i.get("type") == "radio" and i.get("name") == "hard"
    ]
    assert gone_radios == []
    assert "data-dialog-close" in gone_get.text

    # Permanent delete of already soft-deleted document
    gone_hard = await client.post(
        f"/c/dialog_soft_tickets/d/{gone_id}/delete",
        data={"hard": "1", "confirm": "delete"},
        headers=HTMX_DIALOG,
    )
    assert gone_hard.status_code == 200
    assert gone_hard.headers.get("hx-reswap") == "none"
    gone_triggers = _triggers(gone_hard)
    assert gone_triggers.get("admin:close-dialog") is True
    assert "undo_url" not in gone_triggers["admin:toast"]
    assert (
        await db["dialog_soft_tickets"].find_one({"title": "gone-one"}) is None
    )


async def test_htmx_hard_delete_one_wrong_word_returns_inline_dialog_error(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    doc_id = await _id_of(db, "dialog_soft_tickets", "title", "live-one")

    bad = await client.post(
        f"/c/dialog_soft_tickets/d/{doc_id}/delete",
        data={"hard": "1", "confirm_word": "wrong"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(bad, 400, "Type the word delete to confirm")
    form = _tag_by_id(bad.text, "form", "delete-form")
    assert form.get("hx-target") == "#admin-dialog-body"
    assert (
        await db["dialog_soft_tickets"].find_one({"title": "live-one"})
        is not None
    )


async def test_htmx_delete_one_errors_never_return_error_page(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    await init_on(scratch_db, Ticket, GuardedTicket)
    await scratch_db["dialog_tickets"].insert_one(
        {"title": "one", "status": "open"}
    )
    await scratch_db["dialog_guarded_tickets"].insert_one({"title": "locked"})
    doc_id = await _id_of(scratch_db, "dialog_tickets", "title", "one")
    guarded_id = await _id_of(
        scratch_db, "dialog_guarded_tickets", "title", "locked"
    )
    missing_id = str(ObjectId())

    class GuardedAdmin(ModelAdmin):
        run_hooks = True

    full = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[Ticket, GuardedTicket],
        registry={GuardedTicket: GuardedAdmin},
    )
    readonly = await make_client(
        AdminConfig(key=KEY, mode=Mode.READ_ONLY),
        models=[Ticket],
    )

    # 404 missing collection (intercepted by collection_guard -> dialog error)
    r404_col = await full.get(
        "/c/no_such_collection/delete", headers=HTMX_DIALOG
    )
    _assert_dialog_error(r404_col, 404, "There is no such collection")

    # 404 missing collection on a non-dialog, non-restore HTMX request falls back to error.html
    r404_other = await full.get("/c/no_such_collection", headers=HTMX_INLINE)
    assert r404_other.status_code == 404
    assert "<!doctype html>" in r404_other.text.lower()

    # 404 missing collection on a non-HTMX request falls back to error.html
    r404_plain = await full.get("/c/no_such_collection")
    assert r404_plain.status_code == 404
    assert "<!doctype html>" in r404_plain.text.lower()

    # 404 missing document
    r404 = await full.get(
        f"/c/dialog_tickets/d/{missing_id}/delete", headers=HTMX_DIALOG
    )
    _assert_dialog_error(r404, 404, "There is no such document", missing_id)

    # 403 read-only mode
    r403 = await readonly.get(
        f"/c/dialog_tickets/d/{doc_id}/delete", headers=HTMX_DIALOG
    )
    _assert_dialog_error(
        r403,
        403,
        "This is not allowed here",
        "Delete is not among the rights you hold on &#39;dialog_tickets&#39;. "
        "Your rights here: Export, History, Query, View. "
        "Ask for the missing right.",
    )

    # 400 hook error on delete
    r_hook = await full.post(
        f"/c/dialog_guarded_tickets/d/{guarded_id}/delete",
        data={},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(r_hook, 400, "The deletion was refused")
    assert (
        await scratch_db["dialog_guarded_tickets"].find_one(
            {"title": "locked"}
        )
        is not None
    )

    # 503 edit log refused
    await refuse_edit_log(None)
    r503 = await full.post(
        f"/c/dialog_tickets/d/{doc_id}/delete",
        data={},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(r503, 503, "Nothing was changed")
    assert (
        await scratch_db["dialog_tickets"].find_one({"title": "one"})
        is not None
    )


async def test_htmx_delete_one_from_document_page_refreshes_or_redirects(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    soft_id = await _id_of(db, "dialog_soft_tickets", "title", "live-one")
    plain_id = await _id_of(db, "dialog_tickets", "title", "alpha")

    # Soft-delete invoked from the single-document page redirects to ?deleted=1
    # so the deleted banner and Restore button render with HTTP 200 instead of 404.
    soft_headers = {
        **HTMX_DIALOG,
        "HX-Current-URL": f"http://testserver/c/dialog_soft_tickets/d/{soft_id}",
    }
    soft_done = await client.post(
        f"/c/dialog_soft_tickets/d/{soft_id}/delete",
        data={"hard": "0"},
        headers=soft_headers,
    )
    assert soft_done.status_code == 200
    soft_triggers = _triggers(soft_done)
    expected_redirect = f"/c/dialog_soft_tickets/d/{soft_id}?deleted=1"
    assert soft_triggers["admin:refresh-list"]["redirect_url"] == (
        expected_redirect
    )
    assert "reload_page" not in soft_triggers["admin:refresh-list"]
    assert soft_triggers["admin:toast"]["undo_url"] == (
        f"/c/dialog_soft_tickets/d/{soft_id}/restore"
    )
    # Without ?deleted=1 the document detail page returns 404; with it, 200 + Restore.
    plain_get = await client.get(f"/c/dialog_soft_tickets/d/{soft_id}")
    assert plain_get.status_code == 404
    after_redirect = await client.get(expected_redirect)
    assert after_redirect.status_code == 200
    assert "This document was deleted" in after_redirect.text
    assert "Restore" in after_redirect.text

    # Hard/plain delete invoked from the single-document page redirects to collection
    plain_headers = {
        **HTMX_DIALOG,
        "HX-Current-URL": f"http://testserver/c/dialog_tickets/d/{plain_id}",
    }
    plain_done = await client.post(
        f"/c/dialog_tickets/d/{plain_id}/delete",
        data={},
        headers=plain_headers,
    )
    assert plain_done.status_code == 200
    plain_triggers = _triggers(plain_done)
    assert plain_triggers["admin:refresh-list"]["redirect_url"] == (
        "/c/dialog_tickets"
    )

    # List page whose query string happens to mention the doc path must NOT redirect
    beta_id = await _id_of(db, "dialog_tickets", "title", "beta")
    list_with_doc_in_query = {
        **HTMX_DIALOG,
        "HX-Current-URL": (
            f"http://testserver/c/dialog_tickets?q=/c/dialog_tickets/d/{beta_id}"
        ),
    }
    list_done = await client.post(
        f"/c/dialog_tickets/d/{beta_id}/delete",
        data={},
        headers=list_with_doc_in_query,
    )
    assert list_done.status_code == 200
    list_refresh = _triggers(list_done)["admin:refresh-list"]
    assert "redirect_url" not in list_refresh
    assert beta_id in list_refresh["removed_ids"]


# ---------------------------------------------------------- delete many HTMX


async def test_htmx_delete_many_without_filter_returns_inline_400_dialog_error(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = ticket_panel
    r_get = await client.get("/c/dialog_tickets/delete", headers=HTMX_DIALOG)
    _assert_dialog_error(
        r_get, 400, "There is nothing to delete yet", "Add a filter first"
    )

    r_post = await client.post(
        "/c/dialog_tickets/delete", data={}, headers=HTMX_DIALOG
    )
    _assert_dialog_error(
        r_post, 400, "There is nothing to delete", "A filter is needed."
    )


async def test_htmx_delete_many_wrong_count_returns_inline_400_in_dialog(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    bad = await client.post(
        "/c/dialog_tickets/delete",
        data={"f": "status|is|open", "confirm": "99", "expected_count": "2"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(bad, 400, "Type the number 2 to confirm")
    form = _tag_by_id(bad.text, "form", "delete-form")
    assert form.get("hx-target") == "#admin-dialog-body"
    assert await db["dialog_tickets"].count_documents({}) == 3


async def test_htmx_delete_selected_succeeds_with_toast_and_clear_selection(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    id_a = await _id_of(db, "dialog_tickets", "title", "alpha")
    id_b = await _id_of(db, "dialog_tickets", "title", "beta")

    opened = await client.get(
        "/c/dialog_tickets/delete",
        params=[("ids", id_a), ("ids", id_b)],
        headers=HTMX_DIALOG,
    )
    assert opened.status_code == 200
    assert "<!doctype html>" not in opened.text.lower()
    assert "Delete 2 documents" in opened.text
    form = _tag_by_id(opened.text, "form", "delete-form")
    assert form.get("hx-post") == "/c/dialog_tickets/delete"
    assert form.get("hx-target") == "#admin-dialog-body"
    assert "data-dialog-close" in opened.text

    done = await client.post(
        "/c/dialog_tickets/delete",
        data={"ids": [id_a, id_b], "confirm": "2", "expected_count": "2"},
        headers=HTMX_DIALOG,
    )
    assert done.status_code == 200
    assert done.headers.get("hx-reswap") == "none"
    triggers = _triggers(done)
    assert triggers.get("admin:close-dialog") is True
    assert triggers["admin:toast"]["tone"] == "ok"
    assert "2" in triggers["admin:toast"]["message"]
    assert "deleted" in triggers["admin:toast"]["message"].lower()
    refresh = triggers["admin:refresh-list"]
    assert refresh["clear_selection"] is True
    assert set(refresh["removed_ids"]) == {id_a, id_b}
    assert await db["dialog_tickets"].count_documents({}) == 1


async def test_htmx_delete_matching_by_filter_raw_and_search_refreshes_in_place(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    await init_on(scratch_db, Ticket)
    await scratch_db["dialog_tickets"].insert_many(
        [
            {"title": "urgent-one", "status": "open"},
            {"title": "urgent-two", "status": "open"},
            {"title": "calm-one", "status": "pending"},
            {"title": "archive-one", "status": "closed"},
        ]
    )

    class SearchableTicketAdmin(ModelAdmin):
        search_fields = ["title"]

    client = await make_embedded_client(
        config_options={"mode": Mode.FULL},
        models=[Ticket],
        registry={Ticket: SearchableTicketAdmin},
    )

    # Filter delete
    by_filter = await client.post(
        "/c/dialog_tickets/delete",
        data={"f": "status|is|open", "confirm": "2", "expected_count": "2"},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    assert by_filter.status_code == 200
    assert by_filter.headers.get("hx-reswap") == "none"
    f_triggers = _triggers(by_filter)
    assert f_triggers.get("admin:close-dialog") is True
    assert f_triggers["admin:toast"]["tone"] == "ok"
    assert "2" in f_triggers["admin:toast"]["message"]
    assert f_triggers["admin:refresh-list"]["reload_page"] is True
    assert await scratch_db["dialog_tickets"].count_documents({}) == 2

    # Raw filter delete
    by_raw = await client.post(
        "/c/dialog_tickets/delete",
        data={"raw": '{"status": "pending"}', "expected_count": "1"},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    assert by_raw.status_code == 200
    assert by_raw.headers.get("hx-reswap") == "none"
    assert _triggers(by_raw)["admin:refresh-list"]["reload_page"] is True
    assert await scratch_db["dialog_tickets"].count_documents({}) == 1

    # Search query delete
    by_search_get = await client.get(
        "/c/dialog_tickets/delete",
        params={"q": "archive"},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    assert by_search_get.status_code == 200
    assert "<!doctype html>" not in by_search_get.text.lower()
    assert "Delete 1 document" in by_search_get.text

    by_search_post = await client.post(
        "/c/dialog_tickets/delete",
        data={"q": "archive", "expected_count": "1"},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    assert by_search_post.status_code == 200
    assert by_search_post.headers.get("hx-reswap") == "none"
    assert (
        _triggers(by_search_post)["admin:refresh-list"]["reload_page"] is True
    )
    assert await scratch_db["dialog_tickets"].count_documents({}) == 0


async def test_htmx_delete_many_on_soft_ticket_soft_and_hard_paths(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel

    # GET shows soft/hard choice for the 2 live open soft tickets
    opened = await client.get(
        "/c/dialog_soft_tickets/delete",
        params={"f": "status|is|open"},
        headers=HTMX_DIALOG,
    )
    assert opened.status_code == 200
    assert "<!doctype html>" not in opened.text.lower()
    assert "confirm_count" in opened.text
    assert "confirm_word" in opened.text

    # Wrong confirm_count on soft-delete -> 400 inline dialog error
    bad_count = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={
            "f": "status|is|open",
            "hard": "0",
            "confirm_count": "99",
            "expected_live": "2",
            "expected_total": "2",
        },
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(bad_count, 400, "Type the number 2 to confirm")

    # Correct soft-delete count -> marks both deleted
    soft_done = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={
            "f": "status|is|open",
            "hard": "0",
            "confirm_count": "2",
            "expected_live": "2",
            "expected_total": "2",
        },
        headers=HTMX_DIALOG,
    )
    assert soft_done.status_code == 200
    assert soft_done.headers.get("hx-reswap") == "none"
    s_triggers = _triggers(soft_done)
    assert s_triggers.get("admin:close-dialog") is True
    assert s_triggers["admin:toast"]["tone"] == "ok"
    assert "2" in s_triggers["admin:toast"]["message"]
    assert (
        await db["dialog_soft_tickets"].count_documents(
            {"status": "open", "_deleted_at": None}
        )
        == 0
    )
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "open"})
        == 2
    )

    # Wrong confirm_word on hard-delete of the now soft-deleted docs -> 400
    bad_word = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={
            "f": "status|is|open",
            "hard": "1",
            "confirm_word": "nope",
            "expected_count": "2",
        },
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(bad_word, 400, "Type the word delete to confirm")

    # Correct confirm_word -> permanently removes both
    hard_done = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={
            "f": "status|is|open",
            "hard": "1",
            "confirm_word": "delete",
            "expected_count": "2",
        },
        headers=HTMX_DIALOG,
    )
    assert hard_done.status_code == 200
    assert hard_done.headers.get("hx-reswap") == "none"
    h_triggers = _triggers(hard_done)
    assert h_triggers.get("admin:close-dialog") is True
    assert "undo_url" not in h_triggers["admin:toast"]
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "open"})
        == 0
    )


async def test_htmx_delete_many_errors_invalid_filter_readonly_and_journal(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    await init_on(scratch_db, Ticket)
    await scratch_db["dialog_tickets"].insert_many(
        [
            {"title": "one", "status": "open"},
            {"title": "two", "status": "open"},
        ]
    )
    full = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL), models=[Ticket]
    )
    readonly = await make_client(
        AdminConfig(key=KEY, mode=Mode.READ_ONLY), models=[Ticket]
    )

    # Invalid filter syntax
    bad_f = await full.get(
        "/c/dialog_tickets/delete",
        params={"f": "not_valid_syntax"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(bad_f, 400, "There is nothing to delete yet")

    # Invalid raw JSON filter
    bad_raw = await full.post(
        "/c/dialog_tickets/delete",
        data={"raw": "{bad json"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(bad_raw, 400, "There is nothing to delete")

    # 403 read-only mode
    r403_get = await readonly.get(
        "/c/dialog_tickets/delete",
        params={"f": "status|is|open"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(
        r403_get,
        403,
        "This is not allowed here",
        "Delete is not among the rights you hold on &#39;dialog_tickets&#39;. "
        "Your rights here: Export, History, Query, View. "
        "Ask for the missing right.",
    )

    r403_post = await readonly.post(
        "/c/dialog_tickets/delete",
        data={"f": "status|is|open", "confirm": "2"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(
        r403_post,
        403,
        "This is not allowed here",
        "Delete is not among the rights you hold on &#39;dialog_tickets&#39;. "
        "Your rights here: Export, History, Query, View. "
        "Ask for the missing right.",
    )

    # 503 edit log refused
    await refuse_edit_log(None)
    r503 = await full.post(
        "/c/dialog_tickets/delete",
        data={"f": "status|is|open", "confirm": "2", "expected_count": "2"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(r503, 503, "Nothing was changed")
    assert await scratch_db["dialog_tickets"].count_documents({}) == 2


# -------------------------------------------------------------- restore HTMX


async def test_htmx_restore_errors_return_toast_never_error_page(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    await init_on(scratch_db, SoftTicket)
    await scratch_db["dialog_soft_tickets"].insert_many(
        [
            {"title": "live-item", "_deleted_at": None},
            {"title": "gone-item", "_deleted_at": GONE_AT},
        ]
    )
    live_id = await _id_of(
        scratch_db, "dialog_soft_tickets", "title", "live-item"
    )
    gone_id = await _id_of(
        scratch_db, "dialog_soft_tickets", "title", "gone-item"
    )
    missing_id = str(ObjectId())

    full = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL), models=[SoftTicket]
    )
    readonly = await make_client(
        AdminConfig(key=KEY, mode=Mode.READ_ONLY), models=[SoftTicket]
    )

    # 400 live document
    r400 = await full.post(
        f"/c/dialog_soft_tickets/d/{live_id}/restore",
        data={},
        headers=HTMX_INLINE,
    )
    _assert_toast_error(r400, 400, "not marked as deleted")

    # 404 missing collection (intercepted by collection_guard -> danger toast)
    r404_col = await full.post(
        f"/c/no_such_collection/d/{gone_id}/restore",
        data={},
        headers=HTMX_INLINE,
    )
    _assert_toast_error(r404_col, 404, "There is no such collection")

    # 400 validation error during restore with run_hooks=True
    await scratch_db["dialog_soft_tickets"].insert_one(
        {"title": None, "_deleted_at": GONE_AT}
    )
    broken_row = await scratch_db["dialog_soft_tickets"].find_one(
        {"title": None}
    )
    assert broken_row is not None
    broken_id = str(broken_row["_id"])

    class SoftHooksAdmin(ModelAdmin):
        run_hooks = True

    hooked = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[SoftTicket],
        registry={SoftTicket: SoftHooksAdmin},
    )
    r400_write = await hooked.post(
        f"/c/dialog_soft_tickets/d/{broken_id}/restore",
        data={},
        headers=HTMX_INLINE,
    )
    _assert_toast_error(r400_write, 400)

    # 404 missing document
    r404 = await full.post(
        f"/c/dialog_soft_tickets/d/{missing_id}/restore",
        data={},
        headers=HTMX_INLINE,
    )
    _assert_toast_error(r404, 404, missing_id)

    # 403 read-only
    r403 = await readonly.post(
        f"/c/dialog_soft_tickets/d/{gone_id}/restore",
        data={},
        headers=HTMX_INLINE,
    )
    _assert_toast_error(
        r403,
        403,
        "Delete is not among the rights you hold on 'dialog_soft_tickets'. "
        "Your rights here: Export, History, Query, View. "
        "Ask for the missing right.",
    )
    still_gone = await scratch_db["dialog_soft_tickets"].find_one(
        {"title": "gone-item"}
    )
    assert still_gone is not None
    assert still_gone["_deleted_at"] is not None

    # 503 edit log refused
    await refuse_edit_log(None)
    r503 = await full.post(
        f"/c/dialog_soft_tickets/d/{gone_id}/restore",
        data={},
        headers=HTMX_INLINE,
    )
    _assert_toast_error(r503, 503, "Nothing was changed")
    still_gone_after = await scratch_db["dialog_soft_tickets"].find_one(
        {"title": "gone-item"}
    )
    assert still_gone_after is not None
    assert still_gone_after["_deleted_at"] is not None


# --------------------------------------------------------- bulk actions HTMX


async def test_htmx_bulk_action_confirm_and_run_succeeds_with_toast(
    widget_world: tuple[Callable[..., Any], AsyncDatabase[Any]],
) -> None:
    start, db = widget_world
    client = await start()
    id_a = await _id_of(db, "dialog_widgets", "label", "bolt")
    id_b = await _id_of(db, "dialog_widgets", "label", "nut")

    confirm = await client.post(
        "/c/dialog_widgets/action",
        data={"action": "archive_widgets", "id": [id_a, id_b]},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    assert confirm.status_code == 200
    assert "<!doctype html>" not in confirm.text.lower()
    forms = _find_tags(confirm.text, "form")
    assert len(forms) == 1
    assert forms[0].get("hx-post") == "/c/dialog_widgets/action/run"
    assert forms[0].get("hx-target") == "#admin-dialog-body"
    assert forms[0].get("hx-swap") == "innerHTML"
    assert "data-dialog-close" in confirm.text

    ran = await client.post(
        "/c/dialog_widgets/action/run",
        data={"action": "archive_widgets", "id": [id_a, id_b]},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    assert ran.status_code == 200
    assert ran.headers.get("hx-reswap") == "none"
    triggers = _triggers(ran)
    assert triggers.get("admin:close-dialog") is True
    assert triggers["admin:toast"]["tone"] == "ok"
    assert "Done on 2 documents." in triggers["admin:toast"]["message"]
    assert triggers["admin:refresh-list"]["clear_selection"] is True
    assert triggers["admin:refresh-list"]["reload_page"] is True
    assert await db["dialog_widgets"].count_documents({"archived": True}) == 2


async def test_htmx_bulk_action_errors_stay_in_dialog_never_error_page(
    widget_world: tuple[Callable[..., Any], AsyncDatabase[Any]],
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    start, db = widget_world
    client = await start()
    readonly = await start(mode=Mode.READ_ONLY)
    id_a = await _id_of(db, "dialog_widgets", "label", "bolt")
    missing_id = str(ObjectId())

    # 0 selected (400)
    r_empty = await client.post(
        "/c/dialog_widgets/action",
        data={"action": "archive_widgets"},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    _assert_dialog_error(
        r_empty,
        400,
        "Nothing is selected",
        "Tick at least one document first.",
    )

    # >100 selected (400)
    too_many = [str(ObjectId()) for _ in range(MAX_SELECTED + 1)]
    r_many = await client.post(
        "/c/dialog_widgets/action",
        data={"action": "archive_widgets", "id": too_many},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    _assert_dialog_error(
        r_many,
        400,
        "Too many documents",
        f"at most {MAX_SELECTED} documents",
    )

    # 403 read-only
    r_403 = await readonly.post(
        "/c/dialog_widgets/action",
        data={"action": "archive_widgets", "id": [id_a]},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    _assert_dialog_error(
        r_403,
        403,
        "This is not allowed here",
        "Change is not among the rights you hold on &#39;dialog_widgets&#39;. "
        "Your rights here: Export, History, Query, View. "
        "Ask for the missing right.",
    )

    # 404 missing doc
    r_404 = await client.post(
        "/c/dialog_widgets/action",
        data={"action": "archive_widgets", "id": [missing_id]},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    _assert_dialog_error(
        r_404,
        404,
        "Nothing to run on",
        "None of the selected documents can be found.",
    )

    # 500 host exception
    r_500 = await client.post(
        "/c/dialog_widgets/action/run",
        data={"action": "fail_widgets", "id": [id_a]},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    _assert_dialog_error(
        r_500, 500, "The action failed", "the action failed: RuntimeError"
    )

    # 503 journal refused
    await refuse_edit_log(None)
    r_503 = await client.post(
        "/c/dialog_widgets/action/run",
        data={"action": "archive_widgets", "id": [id_a]},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    _assert_dialog_error(r_503, 503, "Nothing was changed")


async def test_htmx_bulk_action_unknown_action_and_collection_without_actions(
    widget_world: tuple[Callable[..., Any], AsyncDatabase[Any]],
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    start, wdb = widget_world
    wclient = await start()
    wid = await _id_of(wdb, "dialog_widgets", "label", "bolt")

    # 404 missing collection (intercepted by collection_guard -> dialog error)
    no_col = await wclient.post(
        "/c/no_such_collection/action",
        data={"action": "archive_widgets", "id": [wid]},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    _assert_dialog_error(no_col, 404, "There is no such collection")

    # Unknown action -> 400 inline dialog error
    unknown = await wclient.post(
        "/c/dialog_widgets/action",
        data={"action": "nonexistent_action", "id": [wid]},
        headers=EMBEDDED_HTMX_DIALOG,
    )
    _assert_dialog_error(unknown, 400, "No such action", "nonexistent_action")

    # Collection with no actions -> 404 inline dialog error
    tclient, tdb = ticket_panel
    tid = await _id_of(tdb, "dialog_tickets", "title", "alpha")
    no_actions = await tclient.post(
        "/c/dialog_tickets/action",
        data={"action": "archive_widgets", "id": [tid]},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(
        no_actions,
        404,
        "There are no actions here",
        "dialog_tickets has no actions.",
    )


# ---------------------------------------------- progressive enhancement check


async def test_non_htmx_delete_restore_and_action_still_return_full_pages(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
    widget_world: tuple[Callable[..., Any], AsyncDatabase[Any]],
    refuse_edit_log: Callable[[str | None], Any],
) -> None:
    client, db = ticket_panel
    doc_id = await _id_of(db, "dialog_tickets", "title", "gamma")
    live_soft_id = await _id_of(db, "dialog_soft_tickets", "title", "live-one")
    gone_soft_id = await _id_of(db, "dialog_soft_tickets", "title", "gone-one")
    missing_id = str(ObjectId())

    page = await client.get(f"/c/dialog_tickets/d/{doc_id}/delete")
    assert page.status_code == 200
    assert "<!doctype html>" in page.text.lower()

    boosted = await client.get(
        f"/c/dialog_tickets/d/{doc_id}/delete",
        headers={"HX-Request": "true", "HX-Boosted": "true"},
    )
    assert boosted.status_code == 200
    assert "<!doctype html>" in boosted.text.lower()

    deleted = await client.post(
        f"/c/dialog_tickets/d/{doc_id}/delete",
        data={},
        headers=TOKEN,
        follow_redirects=False,
    )
    assert deleted.status_code == 303

    # Non-HTMX restore paths (404 missing, 400 live, 303 redirect, 503 journal)
    r404 = await client.post(
        f"/c/dialog_soft_tickets/d/{missing_id}/restore",
        data={},
        headers=TOKEN,
    )
    assert r404.status_code == 404
    assert "<!doctype html>" in r404.text.lower()

    r400 = await client.post(
        f"/c/dialog_soft_tickets/d/{live_soft_id}/restore",
        data={},
        headers=TOKEN,
    )
    assert r400.status_code == 400
    assert "<!doctype html>" in r400.text.lower()

    r303 = await client.post(
        f"/c/dialog_soft_tickets/d/{gone_soft_id}/restore",
        data={},
        headers=TOKEN,
        follow_redirects=False,
    )
    assert r303.status_code == 303

    start, wdb = widget_world
    wclient = await start()
    wid = await _id_of(wdb, "dialog_widgets", "label", "washer")
    confirm = await wclient.post(
        "/c/dialog_widgets/action",
        data={"action": "archive_widgets", "id": [wid]},
        headers=EMBEDDED_TOKEN,
    )
    assert confirm.status_code == 200
    assert "<!doctype html>" in confirm.text.lower()

    ran = await wclient.post(
        "/c/dialog_widgets/action/run",
        data={"action": "archive_widgets", "id": [wid]},
        headers=EMBEDDED_TOKEN,
    )
    assert ran.status_code == 200
    assert "<!doctype html>" in ran.text.lower()
    assert "Done on 1 documents." in ran.text

    # Re-soft-delete gone_soft_id and trigger non-HTMX 503 restore error
    await db["dialog_soft_tickets"].update_one(
        {"_id": ObjectId(gone_soft_id)}, {"$set": {"_deleted_at": GONE_AT}}
    )
    await refuse_edit_log(None)
    r503 = await client.post(
        f"/c/dialog_soft_tickets/d/{gone_soft_id}/restore",
        data={},
        headers=TOKEN,
    )
    assert r503.status_code == 503
    assert "<!doctype html>" in r503.text.lower()


# -------------------------------------------- preview-bound expected_count


def _hidden_inputs(html: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for attrs in _find_tags(html, "input"):
        if attrs.get("type") == "hidden" and attrs.get("name"):
            result[attrs["name"]] = attrs.get("value") or ""
    return result


async def test_hard_delete_by_filter_refuses_when_count_changes_between_preview_and_confirm(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    # Preview: 1 already-deleted document matches status=closed
    preview = await client.get(
        "/c/dialog_soft_tickets/delete",
        params={"f": "status|is|closed", "hard": "1"},
        headers=HTMX_DIALOG,
    )
    assert preview.status_code == 200
    hidden = _hidden_inputs(preview.text)
    assert hidden.get("expected_count") == "1"

    # Race: 3 live documents now match the same filter before confirm
    await db["dialog_soft_tickets"].insert_many(
        [
            {
                "title": f"new-closed-{i}",
                "status": "closed",
                "_deleted_at": None,
            }
            for i in range(3)
        ]
    )

    refused = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={**hidden, "confirm_word": "delete"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(refused, 400, "changed from 1 to 4")
    assert "Delete permanently" in refused.text
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "closed"})
        == 4
    )

    # Refreshed dialog carries the updated count and confirms cleanly
    refreshed = _hidden_inputs(refused.text)
    assert (
        refreshed.get("expected_total") == "4"
        or refreshed.get("expected_count") == "4"
    )
    confirmed = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={**refreshed, "hard": "1", "confirm_word": "delete"},
        headers=HTMX_DIALOG,
    )
    assert confirmed.status_code == 200
    assert _triggers(confirmed).get("admin:close-dialog") is True
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "closed"})
        == 0
    )


async def test_soft_delete_choice_dialog_binds_both_hard_and_soft_expected_counts(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    # Add 1 deleted status=open doc so live=2, total=3 (choice dialog)
    await db["dialog_soft_tickets"].insert_one(
        {"title": "gone-open", "status": "open", "_deleted_at": GONE_AT}
    )

    preview = await client.get(
        "/c/dialog_soft_tickets/delete",
        params={"f": "status|is|open"},
        headers=HTMX_DIALOG,
    )
    assert preview.status_code == 200
    hidden = _hidden_inputs(preview.text)
    assert hidden.get("expected_live") == "2"
    assert hidden.get("expected_total") == "3"

    # Race: 2 new live open docs arrive (now live=4, total=5)
    await db["dialog_soft_tickets"].insert_many(
        [
            {"title": f"raced-open-{i}", "status": "open", "_deleted_at": None}
            for i in range(2)
        ]
    )

    # Permanent delete with stale expected_total=3 must be refused
    refused_hard = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={**hidden, "hard": "1", "confirm_word": "delete"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(refused_hard, 400, "changed from 3 to 5")
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "open"})
        == 5
    )

    # Soft delete with stale expected_live=2 must be refused even if confirm_count=4
    refused_soft = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={**hidden, "hard": "0", "confirm_count": "4"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(refused_soft, 400, "changed from 2 to 4")
    assert (
        await db["dialog_soft_tickets"].count_documents(
            {"status": "open", "_deleted_at": None}
        )
        == 4
    )

    # Confirming with refreshed hidden counts succeeds
    refreshed = _hidden_inputs(refused_hard.text)
    assert refreshed.get("expected_total") == "5"
    done = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={**refreshed, "hard": "1", "confirm_word": "delete"},
        headers=HTMX_DIALOG,
    )
    assert done.status_code == 200
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "open"})
        == 0
    )


async def test_delete_many_refuses_invalid_expected_count_and_allows_unchanged_choice_hard_delete(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel
    await db["dialog_soft_tickets"].insert_one(
        {"title": "gone-open", "status": "open", "_deleted_at": GONE_AT}
    )

    preview = await client.get(
        "/c/dialog_soft_tickets/delete",
        params={"f": "status|is|open"},
        headers=HTMX_DIALOG,
    )
    assert preview.status_code == 200
    hidden = _hidden_inputs(preview.text)
    assert hidden.get("expected_live") == "2"
    assert hidden.get("expected_total") == "3"

    # Malformed and negative expected_total/expected_live are rejected with full message
    invalid_msg = (
        "The expected document count is not valid. "
        "Review the list and confirm again."
    )
    for bad_data in (
        {
            **hidden,
            "expected_total": "bogus",
            "hard": "1",
            "confirm_word": "delete",
        },
        {
            **hidden,
            "expected_total": "-2",
            "hard": "1",
            "confirm_word": "delete",
        },
        {
            **hidden,
            "expected_live": "bogus",
            "hard": "0",
            "confirm_count": "2",
        },
        {**hidden, "expected_live": "-1", "hard": "0", "confirm_count": "2"},
    ):
        malformed = await client.post(
            "/c/dialog_soft_tickets/delete",
            data=bad_data,
            headers=HTMX_DIALOG,
        )
        _assert_dialog_error(malformed, 400, invalid_msg)
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "open"})
        == 3
    )

    # Omitting expected_* on POST is rejected (cannot bypass preview binding)
    missing_msg = (
        "Preview the matching documents before confirming the deletion."
    )
    omitted_hard = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={"f": "status|is|open", "hard": "1", "confirm_word": "delete"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(omitted_hard, 400, missing_msg)
    omitted_soft = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={"f": "status|is|open", "hard": "0", "confirm_count": "2"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(omitted_soft, 400, missing_msg)
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "open"})
        == 3
    )

    # Unchanged choice dialog hard delete succeeds when live != total
    done = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={**hidden, "hard": "1", "confirm_word": "delete"},
        headers=HTMX_DIALOG,
    )
    assert done.status_code == 200
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "open"})
        == 0
    )


async def test_delete_many_refuses_count_decrease_to_one_and_non_soft_delete_and_omitted_expected_count(
    ticket_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = ticket_panel

    # 1. Non-soft-delete Ticket: preview shows 2 open tickets
    preview = await client.get(
        "/c/dialog_tickets/delete",
        params={"f": "status|is|open"},
        headers=HTMX_DIALOG,
    )
    assert preview.status_code == 200
    hidden = _hidden_inputs(preview.text)
    assert hidden.get("expected_count") == "2"

    # Malformed, negative, and omitted expected_count on non-soft-delete Ticket
    invalid_msg = (
        "The expected document count is not valid. "
        "Review the list and confirm again."
    )
    for bad_val in ("bogus", "-1"):
        bad = await client.post(
            "/c/dialog_tickets/delete",
            data={**hidden, "expected_count": bad_val, "confirm": "2"},
            headers=HTMX_DIALOG,
        )
        _assert_dialog_error(bad, 400, invalid_msg)
    omitted = await client.post(
        "/c/dialog_tickets/delete",
        data={"f": "status|is|open", "confirm": "2"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(
        omitted,
        400,
        "Preview the matching documents before confirming the deletion.",
    )
    assert await db["dialog_tickets"].count_documents({"status": "open"}) == 2

    # Count decrease down to 1 (2 -> 1) must be refused even though count <= 1
    await db["dialog_tickets"].delete_one({"title": "alpha"})
    decreased = await client.post(
        "/c/dialog_tickets/delete",
        data={**hidden, "confirm": "2"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(
        decreased,
        400,
        "The matching count changed from 2 to 1. Review the updated list and confirm again.",
    )
    assert await db["dialog_tickets"].count_documents({"status": "open"}) == 1

    # Count increase from 1 to 2 (1 -> 2) on non-soft-delete Ticket
    refreshed = _hidden_inputs(decreased.text)
    assert refreshed.get("expected_count") == "1"
    await db["dialog_tickets"].insert_one({"title": "delta", "status": "open"})
    increased = await client.post(
        "/c/dialog_tickets/delete",
        data={**refreshed},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(
        increased,
        400,
        "The matching count changed from 1 to 2. Review the updated list and confirm again.",
    )
    assert await db["dialog_tickets"].count_documents({"status": "open"}) == 2

    # 2. Soft-delete choice dialog count decrease down to 1 (live 2 -> 1)
    soft_preview = await client.get(
        "/c/dialog_soft_tickets/delete",
        params={"f": "status|is|open"},
        headers=HTMX_DIALOG,
    )
    assert soft_preview.status_code == 200
    soft_hidden = _hidden_inputs(soft_preview.text)
    assert soft_hidden.get("expected_live") == "2"
    assert soft_hidden.get("expected_total") == "2"

    await db["dialog_soft_tickets"].delete_one({"title": "live-one"})
    soft_decreased = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={**soft_hidden, "hard": "0", "confirm_count": "2"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(
        soft_decreased,
        400,
        "The matching count changed from 2 to 1. Review the updated list and confirm again.",
    )
    assert (
        await db["dialog_soft_tickets"].count_documents(
            {"status": "open", "_deleted_at": None}
        )
        == 1
    )

    # Hard delete decrease (2 -> 1) on the same stale preview
    hard_decreased = await client.post(
        "/c/dialog_soft_tickets/delete",
        data={**soft_hidden, "hard": "1", "confirm_word": "delete"},
        headers=HTMX_DIALOG,
    )
    _assert_dialog_error(
        hard_decreased,
        400,
        "The matching count changed from 2 to 1. Review the updated list and confirm again.",
    )
    assert (
        await db["dialog_soft_tickets"].count_documents({"status": "open"})
        == 1
    )
