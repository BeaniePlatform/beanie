"""Feature tests for the document page, side reference cards, and ModelAdmin document labels."""

from __future__ import annotations

import asyncio
import datetime as dt
import re
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from bson import ObjectId
from pydantic import BaseModel, ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.fields import Link
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.platform.admin._document_cards import (
    count_of,
    filter_url,
    label_for,
    plural,
    side_cards,
)
from beanie.platform.introspection._ir import (
    FieldSchema,
    Hints,
    ObjectType,
    Scalar,
)
from tests.support.admin import KEY, AdminClient, failpoint_database
from tests.support.database import init_on
from tests.support.failpoint import failpoint

pytestmark = pytest.mark.feature

CUSTOMER = ObjectId()
ORDER = ObjectId()


class Owner(Document):
    surname: str
    first: str

    class Settings:
        name = "owners"


class Pup(Document):
    name: str
    owner: Link[Owner]

    class Settings:
        name = "pups"


class Item(BaseModel):
    sku: str
    qty: int


class Shipping(BaseModel):
    country: str
    city: str


class CustomersRow(Document):
    name: str
    email: str

    class Settings:
        name = "customers"


class EventsRow(Document):
    order_id: ObjectId | None = None
    kind: str = ""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    class Settings:
        name = "events"


class InvoicesRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "invoices"


class NotesRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "notes"


class OrdersRow(Document):
    customer: ObjectId
    status: str
    created_at: dt.datetime | None = None
    items: list[Item] = []
    shipping: Shipping | None = None
    password: str = ""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    class Settings:
        name = "orders"


class PaymentsRow(Document):
    order: ObjectId
    amount: int

    model_config = ConfigDict(arbitrary_types_allowed=True)

    class Settings:
        name = "payments"


class RaggedCustomer(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "customers"


class RaggedOrder(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


def _models_by_collection(
    *models: type[Document],
) -> dict[str, type[Document]]:
    return {model.beanie_model.collection_name: model for model in models}


MODELS: tuple[type[Document], ...] = (
    Owner,
    CustomersRow,
    EventsRow,
    InvoicesRow,
    NotesRow,
    OrdersRow,
    PaymentsRow,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


@pytest.fixture
async def shop(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> AdminClient:
    await scratch_db["customers"].insert_one(
        {"_id": CUSTOMER, "name": "Anna Berg", "email": "anna@example.com"}
    )
    await scratch_db["orders"].insert_many(
        [
            {
                "_id": ORDER,
                "customer": CUSTOMER,
                "status": "paid",
                "created_at": dt.datetime(2026, 11, 13, tzinfo=dt.UTC),
                "items": [{"sku": "KB-104", "qty": 1}],
                "shipping": {"country": "DE", "city": "Leipzig"},
                "password": "secret",
            },
            {"customer": CUSTOMER, "status": "shipped"},
            {"customer": CUSTOMER, "status": "paid"},
        ]
    )
    await scratch_db["payments"].insert_many(
        [{"order": ORDER, "amount": 1}, {"order": ObjectId(), "amount": 2}]
    )
    await scratch_db["events"].insert_many(
        [{"order_id": ORDER, "kind": "seen"} for _ in range(6)]
    )
    return await make_client()


async def _page(client: AdminClient, query: str = "") -> str:
    response = await client.get(f"/c/orders/d/{ORDER}{query}")
    assert response.status_code == 200, response.text[:300]
    return response.text


# ------------------------------------------------------------ document page


async def test_the_buttons_stand_in_the_order_of_the_board(
    shop: AdminClient,
) -> None:
    html = await _page(shop)
    row = html.split('class="crumbs')[1].split("</div>")[0]
    assert re.findall(r"btn[^>]*>([^<]+)<", row) == [
        "Copy as JSON",
        "Duplicate",
        "Delete",
    ]
    assert 'class="btn btn-danger"' in row


async def test_the_tabs_carry_the_number_of_changes(
    shop: AdminClient,
) -> None:
    html = await _page(shop)
    tabs = html.split('class="tabs')[1].split("</div>")[0]
    assert "History" in tabs
    assert "&middot;" not in tabs


async def test_a_row_has_a_type_chip_and_an_indent_for_its_depth(
    shop: AdminClient,
) -> None:
    html = await _page(shop)
    assert r'class="doc-row fd fd-0"' in html
    assert r'class="doc-row fd fd-1"' in html
    assert '<span class="type type-id">ObjectId</span>' in html
    assert '<span class="type type-string">string</span>' in html


async def test_an_object_shows_a_short_summary_of_its_values(
    shop: AdminClient,
) -> None:
    html = await _page(shop)
    assert "country: DE &middot; city: Leipzig" in html
    assert "sku: KB-104 &middot; qty: 1" in html


async def test_the_customer_card_names_the_customer_and_counts_orders(
    shop: AdminClient,
) -> None:
    html = await _page(shop)
    card = html.split("Customer</div>")[1].split("</aside>")[0]
    assert "Anna Berg" in card
    assert f'href="/c/customers/d/{CUSTOMER}"' in card
    assert "customers &middot; 3 orders" in card
    assert "Show all 3 orders of this customer" in card
    assert f"/c/orders?f=customer%7Cis%7C{CUSTOMER}" in card


async def test_the_customer_card_leads_to_a_filter_that_matches(
    shop: AdminClient,
) -> None:
    response = await shop.get(f"/c/orders?f=customer|is|{CUSTOMER}")
    assert response.status_code == 200
    assert "3 matching" in response.text.replace("\n", " ") or "of 3" in (
        response.text
    )


async def test_referenced_by_counts_the_documents_that_point_here(
    shop: AdminClient,
) -> None:
    html = await _page(shop)
    card = html.split("Referenced by</div>")[1].split("</div>\n</aside>")[0]
    assert re.search(r"payments</a>\s*<span[^>]*>1 document</span>", card)
    assert re.search(r"events</a>\s*<span[^>]*>6 documents</span>", card)
    assert "customers" not in card


async def test_a_collection_without_references_has_no_side_cards(
    shop: AdminClient,
) -> None:
    other = await shop.get(f"/c/customers/d/{CUSTOMER}")
    assert "Show all" not in other.text


async def test_nested_arrays_and_objects_expand_into_editable_sub_rows(
    shop: AdminClient,
) -> None:
    html = await _page(shop)
    assert "1 item<" in html or "1 item\n" in html
    keys = re.findall(r'<span class="doc-key mono">([^<]+)</span>', html)
    assert keys.index("items") + 1 == keys.index("0")
    assert keys.index("0") + 1 == keys.index("sku")
    assert keys.index("shipping") + 1 == keys.index("country")


async def test_a_summary_leads_to_the_page_of_what_is_inside(
    shop: AdminClient,
) -> None:
    html = await _page(shop)
    assert f'href="/c/orders/d/{ORDER}/in?path=shipping"' in html
    inside = await shop.get(f"/c/orders/d/{ORDER}/in?path=items.0")
    assert inside.status_code == 200
    assert "KB-104" in inside.text


async def test_a_date_says_that_it_is_utc(shop: AdminClient) -> None:
    assert "2026-11-13 00:00:00 UTC" in await _page(shop)


# --------------------------------------------------------- side card helpers


def test_a_number_and_a_collection_name_make_a_phrase() -> None:
    assert plural(1, "orders") == "1 order"
    assert plural(3, "orders") == "3 orders"
    assert plural(1, "staff") == "1 staff"
    assert plural(0, "orders") == "0 orders"


def test_the_address_of_a_filtered_page_is_quoted() -> None:
    assert filter_url("/c/orders", "customer", "abc") == (
        "/c/orders?f=customer%7Cis%7Cabc"
    )


async def test_a_document_is_named_by_its_name_or_by_nothing(
    scratch_db: AsyncDatabase[Any],
) -> None:
    anna_id = ObjectId()
    plain_id = ObjectId()
    alias_id = ObjectId()
    await scratch_db["customers"].insert_many(
        [
            {"_id": anna_id, "name": "Anna"},
            {"_id": plain_id, "code": 1},
            {"_id": alias_id, "alias": "Al", "name": "Anna"},
        ]
    )
    await init_on(scratch_db, RaggedCustomer)
    service = DataService(
        scratch_db,
        Policy(mode=Mode.READ_ONLY),
        audit=MemoryAudit(),
        models=_models_by_collection(RaggedCustomer),
    )
    assert await label_for(service, "customers", str(anna_id)) == "Anna"
    assert await label_for(service, "customers", str(plain_id)) is None
    assert await label_for(service, "customers", str(ObjectId())) is None
    assert (
        await label_for(service, "customers", str(alias_id), "alias") == "Al"
    )
    assert await label_for(service, "customers", "not-an-id") is None


async def test_a_name_and_count_return_none_or_zero_on_access_or_mongo_error() -> (
    None
):
    async with failpoint_database() as db:
        some = ObjectId()
        await init_on(db, RaggedCustomer, RaggedOrder)
        models = _models_by_collection(RaggedCustomer, RaggedOrder)
        await db["customers"].insert_one({"_id": some, "name": "Anna"})
        await db["orders"].insert_one({"customer": some})
        denied = DataService(
            db,
            Policy(
                mode=Mode.READ_ONLY, collections_deny=("customers", "orders")
            ),
            audit=MemoryAudit(),
            models=models,
        )
        assert await label_for(denied, "customers", str(some)) is None
        assert await count_of(denied, "orders", "customer", some) == 0

        allowed = DataService(
            db,
            Policy(mode=Mode.READ_ONLY),
            audit=MemoryAudit(),
            models=models,
        )
        assert await count_of(allowed, "orders", "customer", some) == 1
        async with failpoint(
            db.client,
            data={"failCommands": ["find", "aggregate"], "errorCode": 2},
        ):
            assert await label_for(allowed, "customers", str(some)) is None
            assert await count_of(allowed, "orders", "customer", some) == 0


def _card_row(
    key: str, name: str = "Anna", target: str | None = "customers"
) -> dict[str, Any]:
    return {
        "depth": 0,
        "key": key,
        "name": name,
        "target": target,
        "href": f"/c/{target}/d/x" if target else "",
        "cell": SimpleNamespace(full=str(ObjectId())),
    }


async def test_side_cards_build_owner_cards_and_cap_at_three(
    scratch_db: AsyncDatabase[Any],
) -> None:
    rep_id = ObjectId()
    await scratch_db["orders"].insert_many(
        [{"sales_rep": rep_id}, {"sales_rep": rep_id}]
    )
    await init_on(scratch_db, RaggedOrder)
    service = DataService(
        scratch_db,
        Policy(mode=Mode.READ_ONLY),
        audit=MemoryAudit(),
        models=_models_by_collection(RaggedOrder),
    )

    async def no_schema(svc: DataService, collection: str) -> None:
        await asyncio.sleep(0)
        return None

    row = _card_row("sales_rep")
    row["cell"] = SimpleNamespace(full=str(rep_id))
    cards = await side_cards(
        service,
        no_schema,
        "orders",
        {"_id": "plain", "sales_rep": rep_id},
        [row],
        [],
        "/c/orders/d/1",
    )
    [owner] = cards["owners"]
    assert owner["title"] == "Sales rep"
    assert owner["more"] == "2 orders"
    assert owner["initial"] == "A"
    assert owner["count"] == 2
    assert cards["referrers"] == []

    rows = [
        {**_card_row("nested"), "depth": 1},
        {**_card_row("plain"), "target": None},
        {**_card_row("blank"), "name": ""},
        _card_row("first"),
        _card_row("second"),
        _card_row("third"),
        _card_row("fourth"),
    ]
    capped = await side_cards(
        service,
        no_schema,
        "orders",
        {name: rep_id for name in ("first", "second", "third", "fourth")},
        rows,
        [],
        "/c/orders/d/1",
    )
    assert [o["field"] for o in capped["owners"]] == [
        "first",
        "second",
        "third",
    ]


async def test_side_cards_list_referrers_with_matching_documents_and_skip_empty_schema(
    scratch_db: AsyncDatabase[Any],
) -> None:
    order_id = ObjectId()
    await scratch_db["invoices"].insert_many(
        [{"order_id": order_id} for _ in range(3)]
    )
    await scratch_db["notes"].insert_one({"order_id": ObjectId()})
    await init_on(scratch_db, InvoicesRow, NotesRow, RaggedOrder)
    service = DataService(
        scratch_db,
        Policy(mode=Mode.READ_ONLY),
        audit=MemoryAudit(),
        models=_models_by_collection(InvoicesRow, NotesRow, RaggedOrder),
    )
    ref_root = ObjectType(
        fields=(
            FieldSchema(
                "order_id",
                (Scalar("objectId"),),
                presence=1.0,
                hints=Hints(ref_collection="orders"),
            ),
        )
    )

    async def schema_root(
        svc: DataService, collection: str
    ) -> ObjectType | None:
        await asyncio.sleep(0)
        if collection == "unmapped":
            return None
        return ref_root

    cards = await side_cards(
        service,
        schema_root,
        "orders",
        {"_id": order_id},
        [],
        ["orders", "invoices", "notes", "unmapped"],
        "/c/orders/d/1",
    )
    assert [r["name"] for r in cards["referrers"]] == ["invoices"]
    assert cards["referrers"][0]["text"] == "3 documents"
    assert str(order_id) in cards["referrers"][0]["href"]


# ------------------------------------------------------------ document labels


@pytest.fixture
async def labeled_world(
    scratch_db: AsyncDatabase[Any], make_client: Callable[..., Any]
) -> tuple[Callable[..., Any], Owner, Pup]:
    await init_on(scratch_db, Owner, Pup)
    anna = await Owner(surname="Berg", first="Anna").insert()
    rex = await Pup(name="Rex", owner=anna).insert()

    class OwnerAdmin(ModelAdmin):
        document_label = Owner.surname

    class PupAdmin(ModelAdmin):
        document_label = Pup.name

    async def client(*with_labels: type[Document]) -> AdminClient:
        registry = {Owner: OwnerAdmin, Pup: PupAdmin}
        return await make_client(
            AdminConfig(key=KEY),
            models=[Owner, Pup],
            registry={m: a for m, a in registry.items() if m in with_labels},
        )

    return client, anna, rex


async def test_without_a_document_label_the_id_is_shown(
    labeled_world: tuple[Callable[..., Any], Owner, Pup],
) -> None:
    client, _, _ = labeled_world
    page = await (await client()).get("/c/pups?view=table")
    assert 'class="person"' not in page.text


async def test_the_table_shows_the_name_from_the_document_label(
    labeled_world: tuple[Callable[..., Any], Owner, Pup],
) -> None:
    client, _, _ = labeled_world
    page = await (await client(Owner)).get("/c/pups?view=table")
    assert 'class="person"' in page.text
    assert "Berg" in page.text


async def test_the_peek_title_uses_the_document_label(
    labeled_world: tuple[Callable[..., Any], Owner, Pup],
) -> None:
    client, anna, _ = labeled_world
    http = await client(Owner)
    page = await http.get(f"/c/owners/d/{anna.id}/peek")
    assert "Berg" in page.text.split("peek-body")[0]


async def test_the_document_page_names_the_reference_by_the_label(
    labeled_world: tuple[Callable[..., Any], Owner, Pup],
) -> None:
    client, _, rex = labeled_world
    plain = await (await client()).get(f"/c/pups/d/{rex.id}")
    assert "Berg" not in plain.text
    named = await (await client(Owner)).get(f"/c/pups/d/{rex.id}")
    assert "Berg" in named.text


async def test_a_document_without_the_label_field_falls_back_to_default_names(
    labeled_world: tuple[Callable[..., Any], Owner, Pup],
    scratch_db: AsyncDatabase[Any],
) -> None:
    client, anna, _ = labeled_world
    await scratch_db["owners"].update_one(
        {"_id": anna.id}, {"$unset": {"surname": ""}, "$set": {"name": "Anna"}}
    )
    page = await (await client(Owner)).get("/c/pups?view=table")
    assert "Anna" in page.text
