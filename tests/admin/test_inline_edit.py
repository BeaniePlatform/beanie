"""Feature tests for inline edit backend protocol hardening."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from enum import IntEnum, StrEnum
from html.parser import HTMLParser
from typing import Annotated, Any, Literal

import httpx2
import pytest
from bson import ObjectId
from pydantic import BaseModel, Field, model_validator
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.actions import SaveChanges, before_event
from beanie.platform.admin import ModelAdmin
from beanie.platform.admin._editing import (
    field_text,
    fields_for_edit,
    inline_fields,
    named_values,
    parse_changes,
)
from beanie.platform.admin._models import Declared
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    AdminClient,
    failpoint_database,
    open_admin_client,
    with_edit_log_in_database,
)
from tests.support.admin_flow import editable_fields
from tests.support.database import init_on
from tests.support.failpoint import failpoint

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


class Priority(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3


class SingleTag(StrEnum):
    ONLY = "only"


class AddressPart(BaseModel):
    city: str = Field(min_length=2)


class Parcel(Document):
    title: str
    note: str | None = None
    priority: Annotated[Priority, Field(description="rank")] = Priority.LOW
    optional_priority: Priority | None = None
    tier: Literal[10, 20, 30] = 10
    single: SingleTag = SingleTag.ONLY
    quantity: int = Field(default=0, ge=0)
    address: AddressPart = Field(
        default_factory=lambda: AddressPart(city="Rome")
    )
    scheduled_at: dt.datetime | None = None
    optional_code: str | None = None

    @model_validator(mode="after")
    def _reject_forbidden_title(self) -> Parcel:
        if self.title == "forbidden":
            raise ValueError("title cannot be forbidden")
        return self

    class Settings:
        name = "inline_parcels"
        use_state_management = True
        use_revision = True


class GuardedParcel(Document):
    title: str
    note: str | None = None

    @before_event(SaveChanges)
    async def _guard_title(self) -> None:
        if self.title == "blocked":
            raise ValueError("hook refused this parcel")

    class Settings:
        name = "inline_guarded_parcels"
        use_state_management = True


class GuardedParcelAdmin(ModelAdmin):
    run_hooks = True


MODELS: tuple[type[Document], ...] = (Parcel, GuardedParcel)


class _FieldValueExtractor(HTMLParser):
    """Extract stripped text inside [data-value] of a specific [data-field]."""

    def __init__(self, target_field: str) -> None:
        super().__init__()
        self._target = target_field
        self._in_field_depth = 0
        self._in_value_depth = 0
        self.parts: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        mapping = dict(attrs)
        if self._in_field_depth == 0:
            if mapping.get("data-field") == self._target:
                self._in_field_depth = 1
            return
        self._in_field_depth += 1
        if self._in_value_depth > 0:
            self._in_value_depth += 1
        elif "data-value" in mapping:
            self._in_value_depth = 1

    def handle_endtag(self, tag: str) -> None:
        if self._in_value_depth > 0:
            self._in_value_depth -= 1
        if self._in_field_depth > 0:
            self._in_field_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_value_depth > 0:
            self.parts.append(data)


def _field_value_text(page: str, field_name: str) -> str:
    parser = _FieldValueExtractor(field_name)
    parser.feed(page)
    return "".join(parser.parts).strip()


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    return with_edit_log_in_database(make_client)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _send_inline(
    client: AdminClient,
    collection: str,
    doc_id: Any,
    fields: list[dict[str, Any]],
    *,
    view: str | None = None,
) -> httpx2.Response:
    body: dict[str, Any] = {
        "documents": [{"id": str(doc_id), "fields": fields}]
    }
    if view is not None:
        body["view"] = view
    return await client.post(
        f"/c/{collection}/inline",
        json=body,
        headers=TOKEN,
    )


async def _insert_parcel(
    db: AsyncDatabase[Any], **overrides: Any
) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "Box",
        "note": None,
        "priority": 1,
        "tier": 10,
        "single": "only",
        "quantity": 5,
        "address": {"city": "Rome"},
        "scheduled_at": dt.datetime(2026, 6, 15, 12, 30, 0, tzinfo=dt.UTC),
    }
    base.update(overrides)
    inserted = await db["inline_parcels"].insert_one(base)
    row = await db["inline_parcels"].find_one({"_id": inserted.inserted_id})
    assert row is not None
    return row


# ------------------------------------------------ 1. old_null conflict race


async def test_old_null_detects_concurrent_null_to_empty_string_race(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Parcel])
    row = await _insert_parcel(scratch_db, note="")
    # Client read note=None (old="", old_null=True); server now holds note=""
    reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {
                "name": "note",
                "old": "",
                "old_null": True,
                "new": "mine",
                "null": False,
                "force": False,
            }
        ],
    )
    assert reply.status_code == 200, reply.text
    [result] = reply.json()["results"]
    assert result["status"] == "conflict"
    assert result["conflicts"] == [
        {"name": "note", "current": "", "null": False}
    ]
    after = await scratch_db["inline_parcels"].find_one({"_id": row["_id"]})
    assert after is not None
    assert after["note"] == ""


async def test_old_null_detects_concurrent_empty_string_to_null_race(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Parcel])
    row = await _insert_parcel(scratch_db, note=None)
    # Client read note="" (old="", old_null=False); server now holds note=None
    reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {
                "name": "note",
                "old": "",
                "old_null": False,
                "new": "mine",
                "null": False,
                "force": False,
            }
        ],
    )
    assert reply.status_code == 200, reply.text
    [result] = reply.json()["results"]
    assert result["status"] == "conflict"
    assert result["conflicts"] == [
        {"name": "note", "current": "", "null": True}
    ]
    after = await scratch_db["inline_parcels"].find_one({"_id": row["_id"]})
    assert after is not None
    assert after["note"] is None


async def test_old_null_with_force_overwrites_and_returns_rich_values(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Parcel])
    row = await _insert_parcel(scratch_db, note="")
    reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {
                "name": "note",
                "old": "",
                "old_null": True,
                "new": "forced",
                "null": False,
                "force": True,
            }
        ],
    )
    assert reply.status_code == 200, reply.text
    [result] = reply.json()["results"]
    assert result["status"] == "saved"
    assert isinstance(result["values"]["note"], dict)
    assert result["values"]["note"]["old"] == "forced"
    assert result["values"]["note"]["null"] is False
    assert result["values"]["note"]["text"] == "forced"
    assert result["values"]["note"]["kind"] == "string"
    after = await scratch_db["inline_parcels"].find_one({"_id": row["_id"]})
    assert after is not None
    assert after["note"] == "forced"


async def test_old_null_matching_empty_string_and_omitted_old_null_save_cleanly(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Parcel])
    # Matching old_null=False against stored note="" must not false-conflict
    row_empty = await _insert_parcel(scratch_db, note="")
    reply_match = await _send_inline(
        client,
        "inline_parcels",
        row_empty["_id"],
        [
            {
                "name": "note",
                "old": "",
                "old_null": False,
                "new": "updated",
                "null": False,
                "force": False,
            }
        ],
    )
    assert reply_match.status_code == 200, reply_match.text
    [res_match] = reply_match.json()["results"]
    assert res_match["status"] == "saved"
    assert isinstance(res_match["values"]["note"], dict)
    assert res_match["values"]["note"]["old"] == "updated"
    assert res_match["values"]["note"]["null"] is False
    after_empty = await scratch_db["inline_parcels"].find_one(
        {"_id": row_empty["_id"]}
    )
    assert after_empty is not None
    assert after_empty["note"] == "updated"

    # Omitted old_null stays backward-compatible when "" vs None have same old=""
    row_null = await _insert_parcel(scratch_db, note=None)
    reply_compat = await _send_inline(
        client,
        "inline_parcels",
        row_null["_id"],
        [{"name": "note", "old": "", "new": "compat", "null": False}],
    )
    assert reply_compat.status_code == 200, reply_compat.text
    [res_compat] = reply_compat.json()["results"]
    assert res_compat["status"] == "saved"
    assert isinstance(res_compat["values"]["note"], dict)
    assert res_compat["values"]["note"]["old"] == "compat"
    after_null = await scratch_db["inline_parcels"].find_one(
        {"_id": row_null["_id"]}
    )
    assert after_null is not None
    assert after_null["note"] == "compat"


# ---------------------------------- 2. structured validation & hook errors


async def test_nested_pydantic_validation_error_maps_to_top_level_field_and_full_path(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Parcel])
    row = await _insert_parcel(scratch_db)
    reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {
                "name": "address",
                "old": '{\n  "city": "Rome"\n}',
                "new": '{"city": "A"}',
                "force": False,
            }
        ],
    )
    assert reply.status_code == 200, reply.text
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert any("address.city" in e and "2" in e for e in result["errors"])
    assert "field_errors" in result
    [fe] = result["field_errors"]
    assert fe["field"] == "address"
    assert fe["path"] == "address.city"
    assert "2" in fe["message"]
    assert "address.city" in fe["hint"]


async def test_top_level_validation_parse_locked_and_multi_errors_are_structured(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Parcel])
    row = await _insert_parcel(scratch_db)

    # Top-level Pydantic constraint error (quantity < 0)
    reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [{"name": "quantity", "old": "5", "new": "-3", "force": False}],
    )
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert any("quantity" in e and "0" in e for e in result["errors"])
    [fe] = result["field_errors"]
    assert fe["field"] == "quantity"
    assert fe["path"] == "quantity"
    assert "0" in fe["message"]
    assert "quantity" in fe["hint"]

    # Multiple simultaneous field_errors in one document
    multi_reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {"name": "quantity", "old": "5", "new": "-3", "force": False},
            {
                "name": "address",
                "old": '{\n  "city": "Rome"\n}',
                "new": '{"city": "A"}',
                "force": False,
            },
        ],
    )
    [multi_res] = multi_reply.json()["results"]
    assert multi_res["status"] == "error"
    assert len(multi_res["field_errors"]) == 2
    by_path = {item["path"]: item for item in multi_res["field_errors"]}
    assert set(by_path) == {"quantity", "address.city"}
    assert by_path["quantity"]["field"] == "quantity"
    assert by_path["address.city"]["field"] == "address"
    assert "quantity" in by_path["quantity"]["hint"]
    assert "address.city" in by_path["address.city"]["hint"]

    # Parse error on numeric field
    bad_parse = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {
                "name": "quantity",
                "old": "5",
                "new": "not-a-number",
                "force": False,
            }
        ],
    )
    [parse_res] = bad_parse.json()["results"]
    assert parse_res["status"] == "error"
    assert any("quantity" in e for e in parse_res["errors"])
    [parse_fe] = parse_res["field_errors"]
    assert parse_fe["field"] == "quantity"
    assert parse_fe["path"] == "quantity"
    assert "number" in parse_fe["message"].lower()
    assert "number" in parse_fe["hint"].lower()

    # Locked field error (_id)
    locked_reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [{"name": "_id", "old": str(row["_id"]), "new": "other"}],
    )
    [locked_res] = locked_reply.json()["results"]
    assert locked_res["status"] == "error"
    assert any("_id" in e for e in locked_res["errors"])
    [locked_fe] = locked_res["field_errors"]
    assert locked_fe["field"] == "_id"
    assert locked_fe["path"] == "_id"
    assert "cannot be changed" in locked_fe["message"]
    assert "read-only" in locked_fe["hint"].lower()

    # Malformed request items in InlinePages.one return structured field_errors
    non_dict_reply = await client.post(
        "/c/inline_parcels/inline",
        json={"documents": ["not-a-document"]},
        headers=TOKEN,
    )
    [non_dict_res] = non_dict_reply.json()["results"]
    assert non_dict_res["status"] == "error"
    assert non_dict_res["errors"] == ["Not a document."]
    [non_dict_fe] = non_dict_res["field_errors"]
    assert non_dict_fe["field"] == ""
    assert non_dict_fe["message"] == "Not a document."
    assert "JSON object" in non_dict_fe["hint"]

    empty_fields_reply = await client.post(
        "/c/inline_parcels/inline",
        json={"documents": [{"id": str(row["_id"]), "fields": []}]},
        headers=TOKEN,
    )
    [empty_fields_res] = empty_fields_reply.json()["results"]
    assert empty_fields_res["status"] == "error"
    assert empty_fields_res["errors"] == ["No fields to save."]
    [empty_fields_fe] = empty_fields_res["field_errors"]
    assert empty_fields_fe["field"] == ""
    assert empty_fields_fe["message"] == "No fields to save."
    assert "field changes" in empty_fields_fe["hint"]

    # Non-dict field entry produces a structured field_error
    bad_entry = await client.post(
        "/c/inline_parcels/inline",
        json={
            "documents": [{"id": str(row["_id"]), "fields": ["not-a-dict"]}]
        },
        headers=TOKEN,
    )
    [entry_res] = bad_entry.json()["results"]
    assert entry_res["status"] == "error"
    [entry_fe] = entry_res["field_errors"]
    assert entry_fe["field"] == ""
    assert "object" in entry_fe["message"]
    assert "JSON object" in entry_fe["hint"]

    # Parse errors across ObjectId, bool (FormError), date, and JSON all include hints
    sample_doc = {
        "_id": 1,
        "owner": ObjectId("6554a1f0c3b2d4e5f6a7b8c9"),
        "active": True,
        "when": dt.datetime(2026, 6, 15, 12, 0, 0, tzinfo=dt.UTC),
        "meta": {"k": "v"},
    }
    parsed = parse_changes(
        sample_doc,
        {
            "f_owner": "bad-oid",
            "f_active": "maybe",
            "f_when": "not-a-date",
            "f_meta": "{broken",
        },
    )
    by_field = {item["field"]: item for item in parsed.field_errors}
    assert set(by_field) == {"owner", "active", "when", "meta"}
    assert "ObjectId" in by_field["owner"]["hint"]
    assert "true or false" in by_field["active"]["hint"]
    assert "YYYY-MM-DD" in by_field["when"]["hint"]
    assert "valid value" in by_field["meta"]["hint"]


async def test_fetch_document_database_error_returns_structured_field_error() -> (
    None
):
    async with failpoint_database() as db:
        await init_on(db, Parcel)
        row = await _insert_parcel(db)
        async with (
            open_admin_client(db, models=[Parcel]) as client,
            failpoint(
                db.client,
                mode={"times": 1},
                data={"failCommands": ["find"], "errorCode": 2},
            ),
        ):
            reply = await _send_inline(
                client,
                "inline_parcels",
                row["_id"],
                [{"name": "title", "old": "Box", "new": "Crate"}],
            )
    assert reply.status_code == 200, reply.text
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert "database" in result["errors"][0].lower()
    [fe] = result["field_errors"]
    assert fe["field"] == ""
    assert fe["path"] == ""
    assert "database" in fe["message"].lower()
    assert "log of the database" in fe["hint"].lower()


async def test_model_validator_error_maps_to_empty_field_in_field_errors(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Parcel])
    row = await _insert_parcel(scratch_db)
    reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [{"name": "title", "old": "Box", "new": "forbidden", "force": False}],
    )
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert any("title cannot be forbidden" in e for e in result["errors"])
    [fe] = result["field_errors"]
    assert fe["field"] == ""
    assert fe["path"] == ""
    assert "title cannot be forbidden" in fe["message"]
    assert "document" in fe["hint"].lower()


async def test_hook_error_maps_to_empty_field_with_message_and_hint(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(
        models=[GuardedParcel],
        registry={GuardedParcel: GuardedParcelAdmin},
    )
    inserted = await scratch_db["inline_guarded_parcels"].insert_one(
        {"title": "ok", "note": None}
    )
    reply = await _send_inline(
        client,
        "inline_guarded_parcels",
        inserted.inserted_id,
        [{"name": "title", "old": "ok", "new": "blocked", "force": False}],
    )
    [result] = reply.json()["results"]
    assert result["status"] == "error"
    assert any("GuardedParcel" in e for e in result["errors"])
    [fe] = result["field_errors"]
    assert fe["field"] == ""
    assert fe["path"] == ""
    assert "GuardedParcel" in fe["message"]
    assert "hook" in fe["message"].lower()
    assert "hook" in fe["hint"].lower()
    assert "not shown" in fe["hint"].lower()


# ----------------------------- 3. IntEnum & timezone-aware datetime fidelity


async def test_int_enum_numeric_literal_and_single_choice_emit_dropdown_options(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Parcel])
    row = await _insert_parcel(scratch_db, priority=99, tier=10, single="only")
    page = (await client.get(f"/c/inline_parcels/d/{row['_id']}")).text
    fields = editable_fields(page)

    # IntEnum emits choices AND preserves unknown legacy stored value 99
    priority_opts = json.loads(fields["priority"].get("data-options") or "[]")
    assert priority_opts == ["1", "2", "3", "99"]

    # Numeric Literal emits choices
    tier_opts = json.loads(fields["tier"].get("data-options") or "[]")
    assert tier_opts == ["10", "20", "30"]

    # Single-choice Enum (>= 1 choice) emits its choice
    single_opts = json.loads(fields["single"].get("data-options") or "[]")
    assert single_opts == ["only"]

    # Unit-level named_values accepts non-string text widgets and >= 1 choices
    rows = {
        r.name: r
        for r in fields_for_edit({"_id": 1, "priority": 2, "single": "only"})
    }
    assert named_values(rows["priority"], {"priority": ["1", "2", "3"]}) == [
        "1",
        "2",
        "3",
    ]
    assert named_values(rows["single"], {"single": ["only"]}) == ["only"]

    # inline_fields with view=None still works cleanly (no model choices)
    plain = inline_fields({"_id": 1, "title": "hi"}, None, {})
    assert plain["title"]["old"] == "hi"
    assert plain["title"]["unset"] == ""

    # Saving an IntEnum value through /inline persists it as an int
    valid_row = await _insert_parcel(scratch_db, priority=1)
    reply = await _send_inline(
        client,
        "inline_parcels",
        valid_row["_id"],
        [{"name": "priority", "old": "1", "new": "2", "force": False}],
    )
    [saved] = reply.json()["results"]
    assert saved["status"] == "saved"
    after = await scratch_db["inline_parcels"].find_one(
        {"_id": valid_row["_id"]}
    )
    assert after is not None
    assert after["priority"] == 2


async def test_timezone_aware_and_naive_datetime_fidelity_on_format_parse_and_save(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    plus_two = dt.timezone(dt.timedelta(hours=2))
    minus_five_thirty = dt.timezone(dt.timedelta(hours=-5, minutes=-30))

    # 1. Non-UTC aware datetimes keep their exact offset
    aware = dt.datetime(2026, 6, 15, 14, 30, 0, tzinfo=plus_two)
    aware_ms = dt.datetime(
        2026, 6, 15, 14, 30, 0, 250000, tzinfo=minus_five_thirty
    )
    assert field_text(aware) == "2026-06-15 14:30:00+02:00"
    assert field_text(aware_ms) == "2026-06-15 14:30:00.250-05:30"

    # Editing aware non-UTC datetime without explicit offset keeps original tzinfo
    document_aware = {"_id": 1, "scheduled_at": aware}
    changes_aware = parse_changes(
        document_aware, {"f_scheduled_at": "2026-06-15 15:00:00"}
    )
    assert changes_aware.errors == []
    parsed_aware = changes_aware.set["scheduled_at"]
    assert parsed_aware == dt.datetime(2026, 6, 15, 15, 0, 0, tzinfo=plus_two)
    assert parsed_aware.utcoffset() == dt.timedelta(hours=2)

    # Editing with an explicit different offset honors the submitted offset
    changes_explicit = parse_changes(
        document_aware, {"f_scheduled_at": "2026-06-15 15:00:00-05:30"}
    )
    assert changes_explicit.errors == []
    assert changes_explicit.set["scheduled_at"].utcoffset() == dt.timedelta(
        hours=-5, minutes=-30
    )

    # 2. UTC-aware datetime formats with +00:00 and stays UTC-aware
    utc_dt = dt.datetime(2026, 6, 15, 12, 30, 0, tzinfo=dt.UTC)
    assert field_text(utc_dt) == "2026-06-15 12:30:00+00:00"
    changes_utc = parse_changes(
        {"_id": 1, "scheduled_at": utc_dt},
        {"f_scheduled_at": "2026-06-15 13:00:00"},
    )
    assert changes_utc.errors == []
    assert changes_utc.set["scheduled_at"] == dt.datetime(
        2026, 6, 15, 13, 0, 0, tzinfo=dt.UTC
    )

    # 3. Naive datetime formats without offset and stays naive (tzinfo is None)
    naive = dt.datetime(2026, 6, 15, 14, 30, 0)
    assert field_text(naive) == "2026-06-15 14:30:00"
    changes_naive = parse_changes(
        {"_id": 1, "scheduled_at": naive},
        {"f_scheduled_at": "2026-06-15 15:00:00"},
    )
    assert changes_naive.errors == []
    assert changes_naive.set["scheduled_at"] == dt.datetime(
        2026, 6, 15, 15, 0, 0
    )
    assert changes_naive.set["scheduled_at"].tzinfo is None

    # 4. Editing a None declared datetime field parses offset or defaults to UTC
    declared = {"scheduled_at": Declared(kind="date", nullable=True)}
    changes_from_none = parse_changes(
        {"_id": 1, "scheduled_at": None},
        {"f_scheduled_at": "2026-06-15 14:30:00+02:00"},
        declared=declared,
    )
    assert changes_from_none.errors == []
    assert changes_from_none.set["scheduled_at"] == aware

    changes_from_none_naive = parse_changes(
        {"_id": 1, "scheduled_at": None},
        {"f_scheduled_at": "2026-06-15 14:30:00"},
        declared=declared,
    )
    assert changes_from_none_naive.errors == []
    assert changes_from_none_naive.set["scheduled_at"] == dt.datetime(
        2026, 6, 15, 14, 30, 0, tzinfo=dt.UTC
    )

    # 5. End-to-end /inline HTTP save of a datetime with +02:00 offset
    client = await make_client(models=[Parcel])
    row = await _insert_parcel(scratch_db, scheduled_at=None)
    reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {
                "name": "scheduled_at",
                "old": "",
                "old_null": True,
                "new": "2026-06-15 14:30:00+02:00",
                "null": False,
                "force": False,
            }
        ],
    )
    assert reply.status_code == 200, reply.text
    [saved] = reply.json()["results"]
    assert saved["status"] == "saved"
    after = await scratch_db["inline_parcels"].find_one({"_id": row["_id"]})
    assert after is not None
    # MongoDB stores UTC instant: 14:30+02:00 == 12:30 UTC
    assert after["scheduled_at"] == dt.datetime(2026, 6, 15, 12, 30, 0)


# --------------------- 4. no-reload rich save payload & HTML fragments


async def test_saved_response_returns_rich_values_html_fragments_and_revision(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(
        models=[Parcel, GuardedParcel],
        registry={GuardedParcel: GuardedParcelAdmin},
    )
    row = await _insert_parcel(scratch_db, title="Alpha", note="initial")
    reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {
                "name": "title",
                "old": "Alpha",
                "new": "<b>Beta</b>",
                "force": False,
            },
            {
                "name": "note",
                "old": "initial",
                "old_null": False,
                "new": "",
                "null": True,
                "force": False,
            },
        ],
        view="table",
    )
    assert reply.status_code == 200, reply.text
    [result] = reply.json()["results"]
    assert result["status"] == "saved"

    after = await scratch_db["inline_parcels"].find_one({"_id": row["_id"]})
    assert after is not None
    rev_key = Parcel.beanie_model.settings.revision_key
    assert rev_key in after
    expected_rev = field_text(after[rev_key])

    title_val = result["values"]["title"]
    assert title_val["old"] == "<b>Beta</b>"
    assert title_val["null"] is False
    assert title_val["text"] == "<b>Beta</b>"
    assert title_val["kind"] == "string"
    assert title_val["full"] == "<b>Beta</b>"
    assert title_val["rev"] == expected_rev
    # Server-rendered HTML fragment is escaped and carries the cell kind class
    assert "cell-string" in title_val["html"]
    assert "&lt;b&gt;Beta&lt;/b&gt;" in title_val["html"]
    assert "<b>" not in title_val["html"]

    note_val = result["values"]["note"]
    assert note_val["old"] == ""
    assert note_val["null"] is True
    assert note_val["text"] == "null"
    assert note_val["kind"] == "null"
    assert note_val["full"] == ""
    assert note_val["rev"] == expected_rev
    assert "cell-null" in note_val["html"]
    assert "null" in note_val["html"]

    # JSON view renders JSON-literal HTML fragment for strings
    json_reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {
                "name": "title",
                "old": "<b>Beta</b>",
                "new": "Gamma",
                "force": False,
            }
        ],
        view="json",
    )
    [json_res] = json_reply.json()["results"]
    assert json_res["status"] == "saved"
    assert "cell-string" in json_res["values"]["title"]["html"]
    assert "&quot;Gamma&quot;" in json_res["values"]["title"]["html"]

    # Model without use_revision=True returns rev=None and still renders HTML
    inserted = await scratch_db["inline_guarded_parcels"].insert_one(
        {"title": "Start", "note": None}
    )
    no_rev_reply = await _send_inline(
        client,
        "inline_guarded_parcels",
        inserted.inserted_id,
        [{"name": "title", "old": "Start", "new": "Finish", "force": False}],
        view="document",
    )
    [no_rev_res] = no_rev_reply.json()["results"]
    assert no_rev_res["status"] == "saved"
    assert no_rev_res["values"]["title"]["rev"] is None
    assert "cell-string" in no_rev_res["values"]["title"]["html"]
    assert "Finish" in no_rev_res["values"]["title"]["html"]


# ---------------- 5. declared-but-missing (not set) optional fields in List/JSON


async def test_unset_optional_fields_appear_as_editable_not_set_rows_in_list_and_json_views(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(models=[Parcel])
    row = await _insert_parcel(scratch_db)
    # optional_code is declared on Parcel (str | None = None) and omitted from row;
    # note is explicitly stored as None.
    assert "optional_code" not in row
    assert "note" in row
    assert row["note"] is None

    for view_mode in ("list", "json"):
        page = (await client.get(f"/c/inline_parcels?view={view_mode}")).text
        fields = editable_fields(page)
        assert "optional_code" in fields, (
            f"optional_code missing in {view_mode} view"
        )
        attrs = fields["optional_code"]
        assert attrs.get("data-unset") == "true", (view_mode, attrs)
        assert "data-null" in attrs
        assert "data-nullable" in attrs
        assert _field_value_text(page, "optional_code") == "(not set)"

        # Explicitly-null stored field must NOT be marked data-unset
        assert "note" in fields
        assert "data-unset" not in fields["note"], (view_mode, fields["note"])

    # Setting a value into the previously unset optional field succeeds via /inline
    reply = await _send_inline(
        client,
        "inline_parcels",
        row["_id"],
        [
            {
                "name": "optional_code",
                "old": "",
                "old_null": True,
                "new": "XYZ-9",
                "null": False,
                "force": False,
            }
        ],
    )
    [saved] = reply.json()["results"]
    assert saved["status"] == "saved"
    assert saved["values"]["optional_code"]["old"] == "XYZ-9"
    assert saved["values"]["optional_code"]["null"] is False
    after = await scratch_db["inline_parcels"].find_one({"_id": row["_id"]})
    assert after is not None
    assert after["optional_code"] == "XYZ-9"
