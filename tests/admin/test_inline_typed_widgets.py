"""Feature tests for typed inline widgets and searchable Link[T] lookup endpoint."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from decimal import Decimal
from enum import IntEnum
from typing import Any, Literal

import pytest
from bson import Decimal128, ObjectId
from bson.dbref import DBRef
from pydantic import ConfigDict, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._codec.ids import id_text, uuid_binary
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.fields import Link, Sensitive
from beanie.platform.access import (
    AccessRole,
    Collections,
    Principal,
    RunMode,
)
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, SERVER_SECRET, AdminClient, SessionClient
from tests.support.admin_flow import editable_fields
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


class PriorityRank(IntEnum):
    LOW = 1
    HIGH = 2


class Author(Document):
    name: str
    pen_name: str
    email: str = ""

    class Settings:
        name = "tw_authors"


class AuthorAdmin(ModelAdmin):
    search_fields = ["pen_name"]
    document_label = "pen_name"


class SoftAuthor(Document):
    name: str

    class Settings:
        name = "tw_soft_authors"
        use_soft_delete = True


class ExcludedContact(Document):
    code: int
    email: str

    class Settings:
        name = "tw_excluded_contacts"


class ExcludedContactAdmin(ModelAdmin):
    exclude = ["email"]


class SecretContact(Document):
    code: int
    email: Sensitive[str]

    class Settings:
        name = "tw_secret_contacts"


class Tenant(Document):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    title: str

    class Settings:
        name = "tw_tenants"


class Category(Document):
    id: str
    label: str

    class Settings:
        name = "tw_categories"


class Region(Document):
    id: int
    name: str

    class Settings:
        name = "tw_regions"


class UnregisteredTarget(Document):
    name: str

    class Settings:
        name = "tw_unregistered_targets"


class CatalogItem(Document):
    model_config = ConfigDict(extra="allow")

    title: str
    stock: int
    weight: float
    price: Decimal
    rank: PriorityRank = PriorityRank.LOW
    tier: Literal[10, 20] = 10
    published_at: dt.datetime
    archived_at: dt.datetime | None = None
    author: Link[Author]
    backup_author: Link[Author] | None = None
    tenant: Link[Tenant] | None = None
    category: Link[Category] | None = None
    region: Link[Region] | None = None
    external_ref: Link[UnregisteredTarget] | None = None
    active: bool = True
    featured: bool | None = None

    class Settings:
        name = "tw_catalog_items"


MODELS: tuple[type[Document], ...] = (
    Author,
    SoftAuthor,
    ExcludedContact,
    SecretContact,
    Tenant,
    Category,
    Region,
    CatalogItem,
)

REGISTRY: dict[type[Document], type[ModelAdmin]] = {
    Author: AuthorAdmin,
    ExcludedContact: ExcludedContactAdmin,
}


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, UnregisteredTarget, skip_indexes=True)
    return MODELS


async def test_lookup_objectid_document_label_search_fields_and_limit_clamping(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    alice = await Author(
        name="Real Alice",
        pen_name="Lovelace Quill",
        email="alice-only@example.com",
    ).insert()
    bob = await Author(
        name="Real Bob",
        pen_name="Hopper Ink",
        email="bob-only@example.com",
    ).insert()
    carol = await Author(
        name="Real Carol",
        pen_name="Turing Press",
        email="carol-only@example.com",
    ).insert()
    extra = [
        Author(name=f"Real {index:02d}", pen_name=f"Writer {index:02d}")
        for index in range(60)
    ]
    await Author.insert_many(extra)

    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        registry=REGISTRY,
    )

    # Search by ModelAdmin.search_fields (pen_name) returns ModelAdmin.document_label (pen_name, NOT name!)
    reply = await client.get("/c/tw_authors/lookup?q=lovelace")
    assert reply.status_code == 200, reply.text
    assert reply.json() == {
        "items": [{"id": id_text(alice.id), "label": "Lovelace Quill"}]
    }

    # Non-search_fields (email and name) MUST NOT match when search_fields is configured
    non_search_email = await client.get(
        "/c/tw_authors/lookup?q=alice-only@example.com"
    )
    assert non_search_email.status_code == 200, non_search_email.text
    assert non_search_email.json()["items"] == []

    non_search_name = await client.get("/c/tw_authors/lookup?q=Real%20Alice")
    assert non_search_name.status_code == 200, non_search_name.text
    assert non_search_name.json()["items"] == []

    # Exact _id match works for ObjectId and still returns document_label
    by_id = await client.get(f"/c/tw_authors/lookup?q={id_text(bob.id)}")
    assert by_id.status_code == 200, by_id.text
    assert by_id.json()["items"] == [
        {"id": id_text(bob.id), "label": "Hopper Ink"}
    ]

    # Malformed ObjectId query does not 500; returns empty items cleanly
    malformed = await client.get(
        "/c/tw_authors/lookup?q=not-a-valid-objectid!"
    )
    assert malformed.status_code == 200, malformed.text
    assert malformed.json()["items"] == []

    # Empty q returns default limit (20)
    empty = await client.get("/c/tw_authors/lookup")
    assert empty.status_code == 200, empty.text
    assert len(empty.json()["items"]) == 20

    # limit clamping: <= 0 clamped to 1, > 50 clamped to 50
    low = await client.get("/c/tw_authors/lookup?limit=0")
    assert low.status_code == 200
    assert len(low.json()["items"]) == 1

    neg = await client.get("/c/tw_authors/lookup?limit=-5")
    assert neg.status_code == 200
    assert len(neg.json()["items"]) == 1

    high = await client.get("/c/tw_authors/lookup?limit=200")
    assert high.status_code == 200
    assert len(high.json()["items"]) == 50

    # Invalid non-integer limit returns 422 cleanly (never 500)
    bad_limit = await client.get("/c/tw_authors/lookup?limit=abc")
    assert bad_limit.status_code == 422

    # Ensure carol is also findable by pen_name
    carol_reply = await client.get("/c/tw_authors/lookup?q=Turing")
    assert carol_reply.status_code == 200
    assert carol_reply.json()["items"] == [
        {"id": id_text(carol.id), "label": "Turing Press"}
    ]


async def test_lookup_supports_uuid_str_and_int_ids_escapes_regex_and_handles_malformed_q(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    tenant_id = uuid.UUID("11111111-2222-4333-8444-555555555555")
    await Tenant(id=tenant_id, title="Acme (EU+UK)").insert()
    await Tenant(title="Beta Corp").insert()

    await Category(id="cat-books", label="Books & Magazines").insert()
    await Category(id="cat-music", label="Vinyl Records").insert()

    await Region(id=42, name="Central Europe").insert()
    await Region(id=99, name="Nordics").insert()

    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        registry=REGISTRY,
    )

    # UUID exact _id match
    by_uuid = await client.get(f"/c/tw_tenants/lookup?q={tenant_id}")
    assert by_uuid.status_code == 200, by_uuid.text
    assert by_uuid.json()["items"] == [
        {"id": str(tenant_id), "label": "Acme (EU+UK)"}
    ]

    # Malformed UUID q does not 500
    bad_uuid = await client.get("/c/tw_tenants/lookup?q=not-a-uuid-at-all")
    assert bad_uuid.status_code == 200, bad_uuid.text
    assert bad_uuid.json()["items"] == []

    # Fallback text search with regex metacharacters safely escaped
    by_regex = await client.get("/c/tw_tenants/lookup?q=(EU%2BUK)")
    assert by_regex.status_code == 200, by_regex.text
    assert by_regex.json()["items"] == [
        {"id": str(tenant_id), "label": "Acme (EU+UK)"}
    ]

    # str _id exact match and fallback text search
    by_str_id = await client.get("/c/tw_categories/lookup?q=cat-books")
    assert by_str_id.status_code == 200, by_str_id.text
    assert by_str_id.json()["items"] == [
        {"id": "cat-books", "label": "Books & Magazines"}
    ]

    by_str_label = await client.get("/c/tw_categories/lookup?q=Vinyl")
    assert by_str_label.status_code == 200, by_str_label.text
    assert by_str_label.json()["items"] == [
        {"id": "cat-music", "label": "Vinyl Records"}
    ]

    # int _id exact match and malformed non-int q without 500
    by_int_id = await client.get("/c/tw_regions/lookup?q=42")
    assert by_int_id.status_code == 200, by_int_id.text
    assert by_int_id.json()["items"] == [
        {"id": "42", "label": "Central Europe"}
    ]

    bad_int = await client.get("/c/tw_regions/lookup?q=not-an-integer")
    assert bad_int.status_code == 200, bad_int.text
    assert bad_int.json()["items"] == []


async def test_lookup_excludes_soft_deleted_documents(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    live = await SoftAuthor(name="Live Author").insert()
    gone = await SoftAuthor(name="Gone Author").insert()
    await gone.delete()

    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        registry=REGISTRY,
    )

    reply = await client.get("/c/tw_soft_authors/lookup?q=Author")
    assert reply.status_code == 200, reply.text
    ids = [item["id"] for item in reply.json()["items"]]
    assert ids == [id_text(live.id)]


async def test_lookup_never_leaks_excluded_or_sensitive_fields_in_labels_or_search(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    excluded = await ExcludedContact(
        code=101, email="hidden-private@example.com"
    ).insert()
    secret = await SecretContact(
        code=202, email=Sensitive("top-secret@example.com")
    ).insert()

    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        registry=REGISTRY,
    )

    # Empty q: excluded field must not appear in label, and label falls back to id_text
    exc_reply = await client.get("/c/tw_excluded_contacts/lookup")
    assert exc_reply.status_code == 200, exc_reply.text
    exc_items = exc_reply.json()["items"]
    assert exc_items == [
        {"id": id_text(excluded.id), "label": id_text(excluded.id)}
    ]
    assert "hidden-private@example.com" not in exc_reply.text

    # Searching by excluded email MUST NOT match
    exc_search = await client.get(
        "/c/tw_excluded_contacts/lookup?q=hidden-private"
    )
    assert exc_search.status_code == 200, exc_search.text
    assert exc_search.json()["items"] == []

    # Empty q: Sensitive field must not appear in label, and label falls back to id_text
    sec_reply = await client.get("/c/tw_secret_contacts/lookup")
    assert sec_reply.status_code == 200, sec_reply.text
    sec_items = sec_reply.json()["items"]
    assert sec_items == [
        {"id": id_text(secret.id), "label": id_text(secret.id)}
    ]
    assert "top-secret@example.com" not in sec_reply.text

    # Searching by Sensitive email MUST NOT match
    sec_search = await client.get("/c/tw_secret_contacts/lookup?q=top-secret")
    assert sec_search.status_code == 200, sec_search.text
    assert sec_search.json()["items"] == []


async def test_lookup_enforces_auth_permissions_and_missing_collection(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
    make_embedded_client: Callable[..., Any],
) -> None:
    await Author(name="Alice", pen_name="Secret Pen").insert()

    # 404 for unknown collection: handled by open_collection
    # (not generic FastAPI {"detail":"Not Found"})
    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        registry=REGISTRY,
    )
    missing = await client.get("/c/no_such_collection/lookup")
    assert missing.status_code == 404
    assert missing.text.strip() != '{"detail":"Not Found"}'
    assert (
        "no_such_collection" in missing.text
        or "not found" in missing.text.lower()
    )

    # 404 when collection is outside user's selected scope (hides existence, no leak)
    out_of_scope = Principal(
        name="regions_only",
        user_id="regions_only",
        roles=(
            AccessRole(
                name="only_regions",
                mode=Mode.READ_ONLY,
                collections=Collections.SELECTED,
                select=(Name("tw_regions"),),
                rights=frozenset({Right.READ}),
            ),
        ),
    )
    scoped_client: SessionClient = await make_embedded_client(
        person=out_of_scope,
        registry=REGISTRY,
    )
    hidden_col = await scoped_client.get("/c/tw_authors/lookup")
    assert hidden_col.status_code == 404
    assert "Secret Pen" not in hidden_col.text

    # 403 when user has the collection in scope but lacks Right.READ (no leak)
    history_only = Principal(
        name="history_reader",
        user_id="history_reader",
        roles=(
            AccessRole(
                name="authors_history_only",
                mode=Mode.READ_ONLY,
                collections=Collections.SELECTED,
                select=(Name("tw_authors"),),
                rights=frozenset({Right.HISTORY}),
            ),
        ),
    )
    embedded: SessionClient = await make_embedded_client(
        person=history_only,
        registry=REGISTRY,
    )
    forbidden = await embedded.get("/c/tw_authors/lookup")
    assert forbidden.status_code == 403
    assert "Secret Pen" not in forbidden.text
    body = forbidden.json()
    assert body.get("error")

    # 401/303 when unauthenticated in server mode (must not leak author data)
    unauth: AdminClient = await make_client(
        AdminConfig(
            run=RunMode.SERVER, secret=SERVER_SECRET, secure_cookies=False
        ),
        signed_in=False,
        registry=REGISTRY,
    )
    denied = await unauth.get("/c/tw_authors/lookup")
    assert denied.status_code in (401, 303)
    assert "Secret Pen" not in denied.text
    if denied.status_code == 303:
        assert "/login" in denied.headers.get("location", "")


async def test_rendered_pages_emit_typed_widget_data_attributes(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    author = await Author(name="Ada", pen_name="Ada Pen").insert()
    tenant_id = uuid.UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
    await Tenant(id=tenant_id, title="Acme").insert()
    await Category(id="cat-1", label="Tech").insert()
    await Region(id=7, name="Alps").insert()

    # Insert document with archived_at and backup_author OMITTED (unset optional typed fields)
    # and an extra DBRef pointing to an unregistered collection ("unregistered_col")
    item_id = ObjectId()
    await scratch_db["tw_catalog_items"].insert_one(
        {
            "_id": item_id,
            "title": "Widget",
            "stock": 42,
            "weight": 1.25,
            "price": Decimal128("19.99"),
            "rank": 1,
            "tier": 10,
            "published_at": dt.datetime(2026, 1, 15, 10, 30, 0, tzinfo=dt.UTC),
            "author": DBRef("tw_authors", author.id),
            "tenant": DBRef("tw_tenants", uuid_binary(str(tenant_id))),
            "category": DBRef("tw_categories", "cat-1"),
            "region": DBRef("tw_regions", 7),
            "external_ref": DBRef("tw_unregistered_targets", ObjectId()),
            "active": True,
        }
    )

    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        registry=REGISTRY,
    )

    doc_path = f"/c/tw_catalog_items/d/{item_id}"
    table_path = (
        "/c/tw_catalog_items?view=table"
        "&cols=title&cols=stock&cols=weight&cols=price&cols=rank&cols=tier"
        "&cols=published_at&cols=archived_at&cols=author&cols=backup_author"
        "&cols=tenant&cols=category&cols=region&cols=external_ref&cols=active&cols=featured"
    )
    list_path = "/c/tw_catalog_items?view=list"
    json_path = "/c/tw_catalog_items?view=json"

    for path in (doc_path, table_path, list_path, json_path):
        page = await client.get(path)
        assert page.status_code == 200, path
        fields = editable_fields(page.text)

        assert fields["stock"].get("data-inputmode") == "numeric", path
        assert fields["weight"].get("data-inputmode") == "decimal", path
        assert fields["price"].get("data-inputmode") == "decimal", path
        assert not fields["title"].get("data-inputmode"), path
        assert not fields["active"].get("data-inputmode"), path

        # IntEnum and Literal[10, 20] retain data-options dropdown metadata
        assert fields["rank"].get("data-options"), path
        assert fields["tier"].get("data-options"), path

        assert fields["published_at"].get("data-widget") == "datetime", path
        assert fields["author"].get("data-lookup") == "/c/tw_authors/lookup", (
            path
        )
        assert fields["tenant"].get("data-lookup") == "/c/tw_tenants/lookup", (
            path
        )
        assert (
            fields["category"].get("data-lookup") == "/c/tw_categories/lookup"
        ), path
        assert fields["region"].get("data-lookup") == "/c/tw_regions/lookup", (
            path
        )

        # DBRef pointing to an unregistered collection MUST NOT emit data-lookup
        assert not fields["external_ref"].get("data-lookup"), path

        # On document and table views, unset optional typed fields appear with typed metadata
        if path in (doc_path, table_path):
            assert fields["archived_at"].get("data-widget") == "datetime", path
            assert "data-nullable" in fields["archived_at"], path
            assert "data-null" in fields["archived_at"], path
            assert fields["featured"].get("data-widget") == "bool", path
            assert "data-nullable" in fields["featured"], path
            assert "data-null" in fields["featured"], path
            assert (
                fields["backup_author"].get("data-lookup")
                == "/c/tw_authors/lookup"
            ), path
            assert "data-nullable" in fields["backup_author"], path
            assert "data-null" in fields["backup_author"], path


async def test_inline_save_round_trips_datetime_and_links_of_any_id_type(
    scratch_db: AsyncDatabase[Any],
    make_client: Callable[..., Any],
) -> None:
    author_a = await Author(name="Author A", pen_name="Pen A").insert()
    author_b = await Author(name="Author B", pen_name="Pen B").insert()
    tenant_a = uuid.UUID("11111111-1111-4111-8111-111111111111")
    tenant_b = uuid.UUID("22222222-2222-4222-8222-222222222222")
    await Tenant(id=tenant_a, title="Tenant A").insert()
    await Tenant(id=tenant_b, title="Tenant B").insert()
    await Category(id="cat-a", label="Cat A").insert()
    await Category(id="cat-b", label="Cat B").insert()
    await Region(id=10, name="North").insert()
    await Region(id=20, name="South").insert()

    # archived_at is None (null -> value transition), region is omitted (unset -> value transition)
    item_id = ObjectId()
    await scratch_db["tw_catalog_items"].insert_one(
        {
            "_id": item_id,
            "title": "Starter",
            "stock": 5,
            "weight": 2.5,
            "price": Decimal128("10.00"),
            "published_at": dt.datetime(2026, 1, 15, 10, 30, 0),
            "archived_at": None,
            "author": DBRef("tw_authors", author_a.id),
            "backup_author": DBRef("tw_authors", author_a.id),
            "tenant": DBRef("tw_tenants", uuid_binary(str(tenant_a))),
            "category": DBRef("tw_categories", "cat-a"),
            "active": True,
        }
    )

    client: AdminClient = await make_client(
        AdminConfig(key=KEY, mode=Mode.FULL),
        registry=REGISTRY,
    )

    page = await client.get(f"/c/tw_catalog_items/d/{item_id}")
    assert page.status_code == 200
    offered = editable_fields(page.text)

    # Verify Slice 3 widget metadata is emitted on the page before saving
    assert offered["published_at"].get("data-widget") == "datetime"
    assert offered["archived_at"].get("data-widget") == "datetime"
    assert offered["region"].get("data-lookup") == "/c/tw_regions/lookup"

    reply = await client.post(
        "/c/tw_catalog_items/inline",
        json={
            "view": "fields",
            "documents": [
                {
                    "id": str(item_id),
                    "fields": [
                        {
                            "name": "published_at",
                            "old": offered["published_at"]["data-old"],
                            "new": "2026-03-10 14:45:30",
                        },
                        {
                            "name": "archived_at",
                            "old": offered["archived_at"]["data-old"],
                            "old_null": True,
                            "new": "2026-03-11 16:00:00+02:00",
                        },
                        {
                            "name": "author",
                            "old": offered["author"]["data-old"],
                            "new": id_text(author_b.id),
                        },
                        {
                            "name": "backup_author",
                            "old": offered["backup_author"]["data-old"],
                            "new": "",
                            "null": True,
                        },
                        {
                            "name": "tenant",
                            "old": offered["tenant"]["data-old"],
                            "new": str(tenant_b),
                        },
                        {
                            "name": "category",
                            "old": offered["category"]["data-old"],
                            "new": "cat-b",
                        },
                        {
                            "name": "region",
                            "old": offered["region"]["data-old"],
                            "old_null": True,
                            "new": "20",
                        },
                    ],
                }
            ],
        },
        headers=TOKEN,
    )
    assert reply.status_code == 200, reply.text
    result = reply.json()["results"][0]
    assert result["status"] == "saved", result
    values = result.get("values") or {}
    assert "published_at" in values
    assert "archived_at" in values
    assert "region" in values
    assert values["backup_author"]["null"] is True

    stored = await scratch_db["tw_catalog_items"].find_one({"_id": item_id})
    assert stored is not None
    assert stored["published_at"] == dt.datetime(2026, 3, 10, 14, 45, 30)
    assert stored["archived_at"] == dt.datetime(2026, 3, 11, 14, 0, 0)
    assert stored["author"] == DBRef("tw_authors", author_b.id)
    assert stored["backup_author"] is None
    assert stored["tenant"] == DBRef("tw_tenants", uuid_binary(str(tenant_b)))
    assert stored["category"] == DBRef("tw_categories", "cat-b")
    assert stored["region"] == DBRef("tw_regions", 20)
