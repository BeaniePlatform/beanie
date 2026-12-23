"""Feature tests for the native <dialog> create/duplicate slide-over drawer."""

from __future__ import annotations

import datetime as dt
import enum
import json
import uuid
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any, Literal

import httpx2
import pytest
from bson import ObjectId
from pydantic import BaseModel, Field, model_validator
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import Insert, before_event
from beanie.platform.access import Mode
from beanie.platform.admin import AdminConfig, ModelAdmin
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
from tests.support.process import REPOSITORY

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


class Priority(enum.StrEnum):
    LOW = "low"
    HIGH = "high"
    URGENT = "urgent"


class MetadataPart(BaseModel):
    region: str = "us"
    weight: int = 1


class CatalogItem(Document):
    title: str = Field(min_length=1)
    quantity: int = Field(default=1, ge=0)
    price: float = Field(default=0.0, ge=0.0)
    active: bool = True
    featured: bool | None = None
    priority: Priority = Priority.LOW
    tier: Literal["free", "pro"] = "free"
    due_at: dt.datetime | None = None
    meta: MetadataPart = Field(default_factory=MetadataPart)
    tags: list[str] = Field(default_factory=list)
    internal_note: str = ""

    class Settings:
        name = "drawer_catalog_items"


class CatalogItemAdmin(ModelAdmin):
    exclude = ["internal_note"]
    fieldsets = [
        ("Basics", {"fields": ["title", "priority", "tier"]}),
        ("Inventory", {"fields": ["quantity", "price", "active", "featured"]}),
    ]


class SoftCatalogItem(Document):
    title: str = Field(min_length=1)

    class Settings:
        name = "drawer_soft_items"
        use_soft_delete = True


class HookedEntry(Document):
    label: str
    stamped: str = ""

    @before_event(Insert)
    def stamp_on_insert(self) -> None:
        if self.label == "forbidden":
            raise RuntimeError("hook blocked insert")
        self.stamped = "by-hook"

    class Settings:
        name = "drawer_hooked_entries"


class HookedEntryAdmin(ModelAdmin):
    run_hooks = True


class UuidRecord(Document):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    label: str

    class Settings:
        name = "drawer_uuid_records"


class StrIdRecord(Document):
    id: str
    label: str

    class Settings:
        name = "drawer_str_records"


class IntIdRecord(Document):
    id: int
    label: str

    class Settings:
        name = "drawer_int_records"


class CompositeIdPart(BaseModel):
    tenant: str
    seq: int


class CompositeIdNote(Document):
    id: CompositeIdPart
    body: str

    class Settings:
        name = "drawer_composite_id_notes"


class RangeRule(Document):
    low: int = 0
    high: int = 10
    secret: str = ""

    @model_validator(mode="after")
    def check_bounds(self) -> RangeRule:
        if self.low > self.high:
            raise ValueError("low must not exceed high")
        return self

    class Settings:
        name = "drawer_range_rules"


class RangeRuleAdmin(ModelAdmin):
    exclude = ["secret"]
    fieldsets = [
        ("Bounds", {"fields": ["low", "high"]}),
        ("Hidden", {"fields": ["secret"]}),
    ]


# ------------------------------------------------------------ HTML helpers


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


class _ElementTextCollector(HTMLParser):
    """Collect text inside elements matching a predicate on (tag, attrs)."""

    def __init__(
        self, predicate: Callable[[str, dict[str, str | None]], bool]
    ) -> None:
        super().__init__()
        self.predicate = predicate
        self.results: list[str] = []
        self._stack: list[tuple[str, list[str] | None]] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        attr_map = dict(attrs)
        buf: list[str] | None = [] if self.predicate(tag, attr_map) else None
        self._stack.append((tag, buf))

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == tag:
                _, buf = self._stack.pop(idx)
                if buf is not None:
                    self.results.append("".join(buf).strip())
                break

    def handle_data(self, data: str) -> None:
        for _, buf in self._stack:
            if buf is not None:
                buf.append(data)


class _SelectParser(HTMLParser):
    """Extract (option_value, is_selected) pairs for a named <select>."""

    def __init__(self, select_name: str) -> None:
        super().__init__()
        self.select_name = select_name
        self.in_target = False
        self.options: list[tuple[str, bool]] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        attr_map = dict(attrs)
        if tag == "select" and attr_map.get("name") == self.select_name:
            self.in_target = True
        elif self.in_target and tag == "option":
            self.options.append(
                (attr_map.get("value") or "", "selected" in attr_map)
            )

    def handle_endtag(self, tag: str) -> None:
        if tag == "select" and self.in_target:
            self.in_target = False


class _FieldsetParser(HTMLParser):
    """Extract (legend_text, [data-create-field names]) for each <fieldset>."""

    def __init__(self) -> None:
        super().__init__()
        self.groups: list[tuple[str, list[str]]] = []
        self._in_fieldset = False
        self._in_legend = False
        self._legend_parts: list[str] = []
        self._fields: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        attr_map = dict(attrs)
        if tag == "fieldset":
            self._in_fieldset = True
            self._legend_parts = []
            self._fields = []
        elif self._in_fieldset and tag == "legend":
            self._in_legend = True
        elif self._in_fieldset and attr_map.get("data-create-field"):
            self._fields.append(attr_map["data-create-field"] or "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "legend" and self._in_legend:
            self._in_legend = False
        elif tag == "fieldset" and self._in_fieldset:
            self.groups.append(
                ("".join(self._legend_parts).strip(), list(self._fields))
            )
            self._in_fieldset = False

    def handle_data(self, data: str) -> None:
        if self._in_legend:
            self._legend_parts.append(data)


def _find_tags(html: str, tag: str) -> list[dict[str, str | None]]:
    parser = _TagCollector(tag)
    parser.feed(html)
    return parser.matches


def _field_error_text(html: str, field_name: str) -> str:
    parser = _ElementTextCollector(
        lambda _t, a: a.get("data-field-error") == field_name
    )
    parser.feed(html)
    assert parser.results, f"Expected data-field-error={field_name!r} in HTML"
    text = parser.results[0]
    assert text, f"Expected non-empty error text for field {field_name!r}"
    return text


def _alert_texts(html: str) -> list[str]:
    parser = _ElementTextCollector(
        lambda _t, a: (
            a.get("role") == "alert" and a.get("data-field-error") is None
        )
    )
    parser.feed(html)
    return [item for item in parser.results if item]


def _warning_texts(html: str) -> list[str]:
    parser = _ElementTextCollector(
        lambda _t, a: "notice-warn" in (a.get("class") or "")
    )
    parser.feed(html)
    return [item for item in parser.results if item]


def _textarea_value(html: str, name: str) -> str:
    parser = _ElementTextCollector(
        lambda t, a: t == "textarea" and a.get("name") == name
    )
    parser.feed(html)
    assert parser.results, f"Expected <textarea name={name!r}> in HTML"
    return parser.results[0]


def _select_options(html: str, name: str) -> list[tuple[str, bool]]:
    parser = _SelectParser(name)
    parser.feed(html)
    assert parser.options, f"Expected <select name={name!r}> with options"
    return parser.options


def _fieldset_fields(html: str) -> list[tuple[str, list[str]]]:
    parser = _FieldsetParser()
    parser.feed(html)
    return parser.groups


def _triggers(response: httpx2.Response) -> dict[str, Any]:
    raw = response.headers.get("hx-trigger")
    assert raw is not None, (
        f"Expected HX-Trigger header, got {dict(response.headers)}"
    )
    parsed = json.loads(raw)
    assert isinstance(parsed, dict)
    return parsed


@pytest.fixture
async def catalog_panel(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[AdminClient, AsyncDatabase[Any]]:
    await init_on(scratch_db, CatalogItem, HookedEntry)
    await scratch_db["drawer_catalog_items"].insert_one(
        {
            "title": "Starter",
            "quantity": 5,
            "price": 12.5,
            "active": True,
            "featured": False,
            "priority": "high",
            "tier": "pro",
            "due_at": dt.datetime(2026, 12, 25, 10, 30, tzinfo=dt.UTC),
            "meta": {"region": "eu", "weight": 3},
            "tags": ["sale", "new"],
            "internal_note": "secret-copy-note",
        }
    )
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[CatalogItem, HookedEntry],
        registry={
            CatalogItem: CatalogItemAdmin,
            HookedEntry: HookedEntryAdmin,
        },
    )
    return client, scratch_db


# ------------------------------------------------------------ wiring & removal


async def test_new_and_duplicate_links_are_wired_to_admin_dialog(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    list_page = (await client.get("/c/drawer_catalog_items")).text
    new_links = [
        a
        for a in _find_tags(list_page, "a")
        if a.get("href") == "/c/drawer_catalog_items/new"
    ]
    assert new_links, "Expected New document link in documents.html"
    assert new_links[0].get("hx-get") == "/c/drawer_catalog_items/new"
    assert new_links[0].get("hx-target") == "#admin-dialog-body"
    assert new_links[0].get("hx-swap") == "innerHTML"

    row = await db["drawer_catalog_items"].find_one({"title": "Starter"})
    assert row is not None
    doc_page = (
        await client.get(f"/c/drawer_catalog_items/d/{row['_id']}")
    ).text
    expected_copy = f"/c/drawer_catalog_items/new?copy={row['_id']}"
    copy_links = [
        a for a in _find_tags(doc_page, "a") if a.get("href") == expected_copy
    ]
    assert copy_links, "Expected Duplicate link in document.html"
    assert copy_links[0].get("hx-get") == expected_copy
    assert copy_links[0].get("hx-target") == "#admin-dialog-body"
    assert copy_links[0].get("hx-swap") == "innerHTML"


async def test_obsolete_new_review_route_and_template_are_removed(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = catalog_panel
    response = await client.post(
        "/c/drawer_catalog_items/new/review",
        data={"document": '{"title": "x"}'},
        headers=TOKEN,
    )
    assert response.status_code in (404, 405)

    template_path = (
        REPOSITORY
        / "beanie"
        / "platform"
        / "admin"
        / "templates"
        / "review.html"
    )
    assert not template_path.exists()


# ------------------------------------------------------------ GET /new drawer


async def test_htmx_get_new_returns_schema_driven_drawer_with_typed_inputs_and_fieldsets(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = catalog_panel
    response = await client.get(
        "/c/drawer_catalog_items/new", headers=HTMX_DIALOG
    )
    assert response.status_code == 200
    body = response.text
    assert "<!doctype html>" not in body.lower()
    assert 'data-dialog-mode="drawer"' in body
    assert 'data-create-tab="form"' in body
    assert 'data-create-tab="json"' in body
    assert 'name="mode"' in body
    assert 'value="form"' in body
    assert 'hx-post="/c/drawer_catalog_items/new/save"' in body
    assert 'hx-target="#admin-dialog-body"' in body

    # Fieldsets render in configured order with exact fields under each heading
    groups = _fieldset_fields(body)
    assert groups == [
        ("Basics", ["title", "priority", "tier"]),
        ("Inventory", ["quantity", "price", "active", "featured"]),
        ("Other", ["due_at", "meta", "tags"]),
    ]

    inputs = {
        tag.get("name"): tag
        for tag in _find_tags(body, "input")
        if tag.get("name")
    }
    selects = {
        tag.get("name"): tag
        for tag in _find_tags(body, "select")
        if tag.get("name")
    }
    textareas = {
        tag.get("name"): tag
        for tag in _find_tags(body, "textarea")
        if tag.get("name")
    }

    # Excluded field is hidden on normal /new (shown only on ?copy= per #1285 B)
    assert "f_internal_note" not in inputs
    assert "f_internal_note" not in selects
    assert "f_internal_note" not in textareas
    assert "f_internal_note" not in body

    assert inputs["f_title"].get("type") == "text"
    assert inputs["f_quantity"].get("inputmode") == "numeric"
    assert inputs["f_quantity"].get("value") == "1"
    assert inputs["f_price"].get("inputmode") == "decimal"
    assert inputs["f_price"].get("value") == "0.0"
    assert inputs["f_due_at"].get("type") == "datetime-local"
    assert "f_meta" in textareas
    assert "f_tags" in textareas
    assert "document" in textareas

    # Each <select> owns its exact choices and default selection
    assert _select_options(body, "f_active") == [
        ("true", True),
        ("false", False),
    ]
    assert _select_options(body, "f_featured") == [
        ("", True),
        ("true", False),
        ("false", False),
    ]
    assert _select_options(body, "f_priority") == [
        ("low", True),
        ("high", False),
        ("urgent", False),
    ]
    assert _select_options(body, "f_tier") == [
        ("free", True),
        ("pro", False),
    ]


async def test_non_htmx_get_new_returns_full_page(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = catalog_panel
    response = await client.get("/c/drawer_catalog_items/new")
    assert response.status_code == 200
    assert "<!doctype html>" in response.text.lower()
    assert 'class="crumbs"' in response.text
    assert 'name="f_title"' in response.text
    assert 'name="document"' in response.text


async def test_unmodeled_collection_new_returns_404_dialog_error_with_models_hint(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    await db["drawer_unmodeled"].insert_one({"kind": "raw", "count": 2})
    response = await client.get(
        "/c/drawer_unmodeled/new", headers={"HX-Request": "true"}
    )
    assert response.status_code == 404
    assert "<!doctype html>" not in response.text.lower()
    assert 'role="alert"' in response.text
    assert "data-dialog-close" in response.text
    assert "There is no such collection" in response.text
    assert "--models" in response.text
    assert "beanie generate models" in response.text


# ------------------------------------------------------------ POST /new/save


async def test_htmx_post_new_save_form_mode_inserts_and_emits_triggers(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    # Browser submits both f_* and document textarea together; mode="form" uses f_*
    response = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={
            "mode": "form",
            "f_title": "Widget Pro",
            "f_quantity": "14",
            "f_price": "29.95",
            "f_active": "false",
            "f_featured": "",
            "f_priority": "urgent",
            "f_tier": "pro",
            "f_due_at": "2026-12-31T15:45",
            "f_meta": '{"region": "apac", "weight": 7}',
            "f_tags": '["alpha", "beta"]',
            "document": "{ignored invalid json when mode is form",
        },
        headers=HTMX_DIALOG,
    )
    assert response.status_code == 200, response.text
    assert response.headers.get("hx-reswap") == "none"

    created = await db["drawer_catalog_items"].find_one(
        {"title": "Widget Pro"}
    )
    assert created is not None
    assert created["quantity"] == 14
    assert created["price"] == 29.95
    assert created["active"] is False
    assert created["featured"] is None
    assert created["priority"] == "urgent"
    assert created["tier"] == "pro"
    assert created["due_at"] == dt.datetime(2026, 12, 31, 15, 45)
    assert created["meta"] == {"region": "apac", "weight": 7}
    assert created["tags"] == ["alpha", "beta"]

    triggers = _triggers(response)
    assert triggers["admin:close-dialog"] is True
    assert triggers["admin:toast"] == {
        "message": "Document created.",
        "tone": "ok",
    }
    assert triggers["admin:refresh-list"] == {
        "redirect_url": f"/c/drawer_catalog_items/d/{created['_id']}"
    }


async def test_htmx_post_new_save_json_mode_inserts_and_emits_triggers(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    # Browser submits both f_* and document together; mode="json" uses document
    response = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={
            "mode": "json",
            "f_title": "Ignored Form Title",
            "f_quantity": "not-a-number",
            "document": json.dumps(
                {"title": "Json Created", "quantity": 3, "price": 9.5}
            ),
        },
        headers=HTMX_DIALOG,
    )
    assert response.status_code == 200, response.text
    assert response.headers.get("hx-reswap") == "none"
    created = await db["drawer_catalog_items"].find_one(
        {"title": "Json Created"}
    )
    assert created is not None
    assert created["quantity"] == 3
    triggers = _triggers(response)
    assert triggers["admin:close-dialog"] is True
    assert triggers["admin:toast"] == {
        "message": "Document created.",
        "tone": "ok",
    }
    assert triggers["admin:refresh-list"] == {
        "redirect_url": f"/c/drawer_catalog_items/d/{created['_id']}"
    }


async def test_non_htmx_post_new_save_form_mode_redirects_303_and_errors_return_full_page(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    bad = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={"mode": "form", "f_title": "Bad Qty", "f_quantity": "abc"},
        headers=TOKEN,
    )
    assert bad.status_code == 400
    assert "<!doctype html>" in bad.text.lower()
    assert 'class="crumbs"' in bad.text
    assert "not a valid number" in _field_error_text(bad.text, "quantity")
    assert 'value="Bad Qty"' in bad.text
    assert 'value="abc"' in bad.text

    response = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={"mode": "form", "f_title": "Plain Post", "f_quantity": "2"},
        headers=TOKEN,
    )
    assert response.status_code == 303
    created = await db["drawer_catalog_items"].find_one(
        {"title": "Plain Post"}
    )
    assert created is not None
    assert response.headers["location"].startswith(
        f"/c/drawer_catalog_items/d/{created['_id']}"
    )
    assert "flash=added_object" in response.headers["location"]


# ------------------------------------------------------------ validation & errors


async def test_form_mode_validation_errors_show_inline_and_preserve_all_typed_values(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    response = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={
            "mode": "form",
            "f_title": "Draft Item",
            "f_quantity": "not-an-int",
            "f_price": "-5.5",
            "f_active": "false",
            "f_featured": "true",
            "f_priority": "high",
            "f_tier": "pro",
            "f_due_at": "2026-12-31T10:15",
            "f_meta": '{"region": "uk", "weight": 9}',
            "f_tags": "{broken-json",
        },
        headers=HTMX_DIALOG,
    )
    assert response.status_code == 400
    body = response.text
    assert "<!doctype html>" not in body.lower()
    assert 'data-dialog-mode="drawer"' in body

    qty_err = _field_error_text(body, "quantity")
    assert "not a valid number" in qty_err
    tags_err = _field_error_text(body, "tags")
    assert "JSON" in tags_err or "Expecting" in tags_err

    # Every typed input and select option is preserved intact
    assert 'value="Draft Item"' in body
    assert 'value="not-an-int"' in body
    assert 'value="-5.5"' in body
    assert 'value="2026-12-31T10:15"' in body
    assert _textarea_value(body, "f_meta") == '{"region": "uk", "weight": 9}'
    assert _textarea_value(body, "f_tags") == "{broken-json"
    assert ("false", True) in _select_options(body, "f_active")
    assert ("true", True) in _select_options(body, "f_featured")
    assert ("high", True) in _select_options(body, "f_priority")
    assert ("pro", True) in _select_options(body, "f_tier")
    assert await db["drawer_catalog_items"].count_documents({}) == 1

    # Pydantic constraint violations (empty title min_length=1 + negative price ge=0)
    constraint = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={
            "mode": "form",
            "f_title": "",
            "f_quantity": "4",
            "f_price": "-2.0",
        },
        headers=HTMX_DIALOG,
    )
    assert constraint.status_code == 400
    title_err = _field_error_text(constraint.text, "title")
    assert "at least 1" in title_err
    price_err = _field_error_text(constraint.text, "price")
    assert "greater than or equal to 0" in price_err
    assert 'value="-2.0"' in constraint.text
    assert 'value="4"' in constraint.text


@pytest.mark.parametrize(
    "raw_json, expected_error, expected_hint",
    [
        ("{oops", "the text is not JSON", "double quotes"),
        ("[1, 2]", "a document is a JSON object", "for example"),
        (
            '{"title": "x", "$bad": 1}',
            "a field name cannot start with $",
            "Rename the field",
        ),
        (
            '{"title": "x", "unknown_col": 1}',
            "unknown_col: the model has no such field",
            "",
        ),
    ],
)
async def test_json_mode_errors_re_render_drawer_preserving_raw_text(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
    raw_json: str,
    expected_error: str,
    expected_hint: str,
) -> None:
    client, db = catalog_panel
    response = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={"mode": "json", "document": raw_json},
        headers=HTMX_DIALOG,
    )
    assert response.status_code == 400
    assert "<!doctype html>" not in response.text.lower()
    assert 'data-dialog-mode="drawer"' in response.text
    assert 'value="json"' in response.text
    alerts = " ".join(_alert_texts(response.text))
    assert expected_error in alerts, alerts
    if expected_hint:
        assert expected_hint in alerts, alerts
    assert _textarea_value(response.text, "document") == raw_json
    assert await db["drawer_catalog_items"].count_documents({}) == 1


async def test_invalid_mode_value_returns_400_alert_in_drawer(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    response = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={"mode": "xml", "document": '{"title": "x"}'},
        headers=HTMX_DIALOG,
    )
    assert response.status_code == 400
    assert "<!doctype html>" not in response.text.lower()
    assert 'data-dialog-mode="drawer"' in response.text
    alerts = " ".join(_alert_texts(response.text))
    assert "mode" in alerts.lower()
    assert await db["drawer_catalog_items"].count_documents({}) == 1


async def test_duplicate_id_policy_and_hook_errors_re_render_drawer_preserving_inputs(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    existing = await db["drawer_catalog_items"].find_one({"title": "Starter"})
    assert existing is not None
    dup_json = json.dumps(
        {"_id": {"$oid": str(existing["_id"])}, "title": "Dup"}
    )
    dup = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={"mode": "json", "document": dup_json},
        headers=HTMX_DIALOG,
    )
    assert dup.status_code == 400
    assert "<!doctype html>" not in dup.text.lower()
    assert 'data-dialog-mode="drawer"' in dup.text
    assert 'value="json"' in dup.text
    dup_alerts = " ".join(_alert_texts(dup.text))
    assert "DuplicateKey" in dup_alerts or "11000" in dup_alerts, dup_alerts
    assert _textarea_value(dup.text, "document") == dup_json

    hook_fail = await client.post(
        "/c/drawer_hooked_entries/new/save",
        data={"mode": "form", "f_label": "forbidden"},
        headers=HTMX_DIALOG,
    )
    assert hook_fail.status_code == 400
    assert "<!doctype html>" not in hook_fail.text.lower()
    assert 'data-dialog-mode="drawer"' in hook_fail.text
    hook_alerts = " ".join(_alert_texts(hook_fail.text))
    assert "a hook of 'HookedEntry' stopped the write" in hook_alerts, (
        hook_alerts
    )
    assert "message is not shown" in hook_alerts, hook_alerts
    assert 'value="forbidden"' in hook_fail.text

    # PolicyError: inserting a document born marked as deleted in Mode.NO_DELETE
    await init_on(scratch_db, SoftCatalogItem)
    no_del_client = await make_client(
        AdminConfig(key=KEY, mode=Mode.NO_DELETE),
        models=[SoftCatalogItem],
    )
    born_gone = json.dumps(
        {
            "title": "Born Gone",
            "_deleted_at": {"$date": "2026-12-01T00:00:00Z"},
        }
    )
    policy_fail = await no_del_client.post(
        "/c/drawer_soft_items/new/save",
        data={"mode": "json", "document": born_gone},
        headers=HTMX_DIALOG,
    )
    assert policy_fail.status_code == 400
    assert "<!doctype html>" not in policy_fail.text.lower()
    assert 'data-dialog-mode="drawer"' in policy_fail.text
    assert 'value="json"' in policy_fail.text
    policy_alerts = " ".join(_alert_texts(policy_fail.text))
    assert "delete" in policy_alerts.lower(), policy_alerts
    assert _textarea_value(policy_fail.text, "document") == born_gone


async def test_journal_error_returns_503_in_drawer_preserving_inputs() -> None:
    async with failpoint_database() as db:
        await init_on(db, CatalogItem)
        async with open_admin_client(db, models=[CatalogItem]) as client:
            await keep_edit_log_in_database(client)
            async with failpoint(
                db.client,
                data={"failCommands": ["insert"], "errorCode": 13},
            ):
                response = await client.post(
                    "/c/drawer_catalog_items/new/save",
                    data={"mode": "form", "f_title": "Keep Me"},
                    headers=HTMX_DIALOG,
                )
            assert response.status_code == 503
            assert "<!doctype html>" not in response.text.lower()
            assert 'data-dialog-mode="drawer"' in response.text
            alerts = " ".join(_alert_texts(response.text))
            assert "edit log cannot be written" in alerts, alerts
            assert "right to write" in alerts, alerts
            assert 'value="Keep Me"' in response.text
            assert await db["drawer_catalog_items"].count_documents({}) == 0


# ------------------------------------------------------------ copy / duplicate


async def test_copy_prefills_form_and_json_strips_id_and_warns_about_hidden_fields(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    source = await db["drawer_catalog_items"].find_one({"title": "Starter"})
    assert source is not None

    response = await client.get(
        f"/c/drawer_catalog_items/new?copy={source['_id']}",
        headers=HTMX_DIALOG,
    )
    assert response.status_code == 200
    body = response.text
    assert "<!doctype html>" not in body.lower()
    assert 'data-dialog-mode="drawer"' in body
    assert 'value="Starter"' in body
    assert 'value="12.5"' in body
    assert '"_id"' not in body

    # #1285 B: hidden/excluded declared field is warned about, carried in form, and in JSON tab
    warnings = " ".join(_warning_texts(body))
    assert "internal_note" in warnings, warnings
    assert "included in the copy" in warnings, warnings
    assert 'name="f_internal_note"' in body
    assert 'value="secret-copy-note"' in body

    json_prefill = json.loads(_textarea_value(body, "document"))
    assert "_id" not in json_prefill
    assert json_prefill["title"] == "Starter"
    assert json_prefill["quantity"] == 5
    assert json_prefill["price"] == 12.5
    assert json_prefill["internal_note"] == "secret-copy-note"

    # Submitting the pre-filled form creates a second document preserving the hidden field
    saved = await client.post(
        "/c/drawer_catalog_items/new/save",
        data={
            "mode": "form",
            "f_title": "Starter Copy",
            "f_quantity": "5",
            "f_price": "12.5",
            "f_active": "true",
            "f_featured": "false",
            "f_priority": "high",
            "f_tier": "pro",
            "f_due_at": "2026-12-25T10:30:00",
            "f_meta": '{"region": "eu", "weight": 3}',
            "f_tags": '["sale", "new"]',
            "f_internal_note": "secret-copy-note",
        },
        headers=HTMX_DIALOG,
    )
    assert saved.status_code == 200, saved.text
    copied = await db["drawer_catalog_items"].find_one(
        {"title": "Starter Copy"}
    )
    assert copied is not None
    assert copied["_id"] != source["_id"]
    assert isinstance(copied["_id"], ObjectId)
    assert copied["internal_note"] == "secret-copy-note"


async def test_copy_with_missing_id_renders_blank_drawer(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, _ = catalog_panel
    missing_id = str(ObjectId())
    response = await client.get(
        f"/c/drawer_catalog_items/new?copy={missing_id}",
        headers=HTMX_DIALOG,
    )
    assert response.status_code == 200
    assert "<!doctype html>" not in response.text.lower()
    assert 'data-dialog-mode="drawer"' in response.text
    assert not _warning_texts(response.text)
    assert 'value="Starter"' not in response.text


async def test_copy_and_create_work_with_uuid_str_and_int_ids(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, UuidRecord, StrIdRecord, IntIdRecord)
    uid = uuid.uuid4()
    await UuidRecord(id=uid, label="from-uuid").insert()
    await StrIdRecord(id="slug-42", label="from-str").insert()
    await IntIdRecord(id=77, label="from-int").insert()

    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[UuidRecord, StrIdRecord, IntIdRecord],
    )
    for collection, doc_id, expected_label in (
        ("drawer_uuid_records", str(uid), "from-uuid"),
        ("drawer_str_records", "slug-42", "from-str"),
        ("drawer_int_records", "77", "from-int"),
    ):
        reply = await client.get(
            f"/c/{collection}/new?copy={doc_id}", headers=HTMX_DIALOG
        )
        assert reply.status_code == 200, collection
        assert "<!doctype html>" not in reply.text.lower(), collection
        assert 'data-dialog-mode="drawer"' in reply.text, collection
        assert f'value="{expected_label}"' in reply.text, collection
        copied_doc = json.loads(_textarea_value(reply.text, "document"))
        assert "_id" not in copied_doc, collection
        assert copied_doc["label"] == expected_label, collection

    # Form-mode POST /new/save for UUID (auto-generated), str (explicit _id), and int (explicit _id)
    uuid_saved = await client.post(
        "/c/drawer_uuid_records/new/save",
        data={"mode": "form", "f_label": "new-uuid"},
        headers=HTMX_DIALOG,
    )
    assert uuid_saved.status_code == 200, uuid_saved.text
    uuid_row = await scratch_db["drawer_uuid_records"].find_one(
        {"label": "new-uuid"}
    )
    assert uuid_row is not None
    assert _triggers(uuid_saved)["admin:refresh-list"][
        "redirect_url"
    ].startswith("/c/drawer_uuid_records/d/")

    str_saved = await client.post(
        "/c/drawer_str_records/new/save",
        data={"mode": "form", "f__id": "slug-99", "f_label": "new-str"},
        headers=HTMX_DIALOG,
    )
    assert str_saved.status_code == 200, str_saved.text
    str_row = await scratch_db["drawer_str_records"].find_one(
        {"_id": "slug-99"}
    )
    assert str_row is not None
    assert str_row["label"] == "new-str"
    assert (
        _triggers(str_saved)["admin:refresh-list"]["redirect_url"]
        == "/c/drawer_str_records/d/slug-99"
    )

    int_saved = await client.post(
        "/c/drawer_int_records/new/save",
        data={"mode": "form", "f__id": "88", "f_label": "new-int"},
        headers=HTMX_DIALOG,
    )
    assert int_saved.status_code == 200, int_saved.text
    int_row = await scratch_db["drawer_int_records"].find_one({"_id": 88})
    assert int_row is not None
    assert int_row["label"] == "new-int"
    assert (
        _triggers(int_saved)["admin:refresh-list"]["redirect_url"]
        == "/c/drawer_int_records/d/88"
    )


# ------------------------------------------------------------ hooks & permissions


async def test_run_hooks_runs_before_insert_hook_on_form_create(
    catalog_panel: tuple[AdminClient, AsyncDatabase[Any]],
) -> None:
    client, db = catalog_panel
    response = await client.post(
        "/c/drawer_hooked_entries/new/save",
        data={"mode": "form", "f_label": "allowed"},
        headers=HTMX_DIALOG,
    )
    assert response.status_code == 200, response.text
    created = await db["drawer_hooked_entries"].find_one({"label": "allowed"})
    assert created is not None
    assert created["stamped"] == "by-hook"


async def test_create_permission_403_renders_dialog_error_on_htmx(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, CatalogItem)
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.READ_ONLY),
        models=[CatalogItem],
    )
    for method, path, data in (
        ("get", "/c/drawer_catalog_items/new", None),
        (
            "post",
            "/c/drawer_catalog_items/new/save",
            {"mode": "form", "f_title": "Nope"},
        ),
    ):
        response = (
            await client.get(path, headers=HTMX_DIALOG)
            if method == "get"
            else await client.post(path, data=data, headers=HTMX_DIALOG)
        )
        assert response.status_code == 403, path
        assert "<!doctype html>" not in response.text.lower(), path
        assert 'role="alert"' in response.text, path
        assert "data-dialog-close" in response.text, path
        assert "not allowed" in response.text.lower(), path

    # Collection-guard refusal on /new without HX-Target still renders _dialog_error.html
    guard_404 = await client.get(
        "/c/no_such_drawer_col/new",
        headers={"HX-Request": "true"},
    )
    assert guard_404.status_code == 404
    assert "<!doctype html>" not in guard_404.text.lower()
    assert 'role="alert"' in guard_404.text
    assert "data-dialog-close" in guard_404.text
    assert "There is no such collection" in guard_404.text
    assert "no_such_drawer_col" in guard_404.text
    assert "--models" in guard_404.text


async def test_model_validator_full_fieldsets_blank_default_and_composite_id(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, RangeRule, CompositeIdNote)
    client = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        models=[RangeRule, CompositeIdNote],
        registry={RangeRule: RangeRuleAdmin},
    )

    # All visible fields are in fieldsets (no "Other" group) and excluded-only fieldset is skipped
    drawer = await client.get("/c/drawer_range_rules/new", headers=HTMX_DIALOG)
    assert drawer.status_code == 200
    assert _fieldset_fields(drawer.text) == [("Bounds", ["low", "high"])]

    # Model-level validator error renders as top-level alert in drawer
    invalid = await client.post(
        "/c/drawer_range_rules/new/save",
        data={"mode": "form", "f_low": "20", "f_high": "5"},
        headers=HTMX_DIALOG,
    )
    assert invalid.status_code == 400
    alerts = " ".join(_alert_texts(invalid.text))
    assert "low must not exceed high" in alerts, alerts
    assert 'value="20"' in invalid.text

    # Blank non-nullable numeric field falls back to model default (low=0)
    ok = await client.post(
        "/c/drawer_range_rules/new/save",
        data={"mode": "form", "f_low": "", "f_high": "7"},
        headers=HTMX_DIALOG,
    )
    assert ok.status_code == 200, ok.text
    stored = await scratch_db["drawer_range_rules"].find_one({"high": 7})
    assert stored is not None
    assert stored["low"] == 0

    # Composite _id type falls back to JSON widget for _id without crashing
    comp_drawer = await client.get(
        "/c/drawer_composite_id_notes/new", headers=HTMX_DIALOG
    )
    assert comp_drawer.status_code == 200
    assert 'name="f__id"' in comp_drawer.text

    # JSON post without explicit mode defaults to json mode cleanly
    no_mode = await client.post(
        "/c/drawer_range_rules/new/save",
        data={"document": '{"low": 1, "high": 2}'},
        headers=TOKEN,
    )
    assert no_mode.status_code == 303
