"""The panel across the kinds of data a model holds: ids, numbers, dates, enums, nested values, nulls, links."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum
from typing import Any, cast

import pytest
from bson import Decimal128, ObjectId
from bson.dbref import DBRef
from pydantic import BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document, View
from beanie.exceptions import ModelAdminError
from beanie.fields import Link
from beanie.platform.admin import AdminConfig, ModelAdmin
from beanie.settings import TimeSeriesConfig
from tests.support.admin import KEY
from tests.support.admin_flow import (
    TOKEN,
    add_document,
    copy_text,
    edit_inline,
    editable_fields,
    inline_edit,
)
from tests.support.database import init_on

pytestmark = pytest.mark.scenario

AWARE = dt.datetime(2025, 6, 1, 12, 30, 45, 123000, tzinfo=dt.UTC)
NAIVE = dt.datetime(2025, 6, 1, 8, 15, 0)


class Plain(Document):
    title: str

    class Settings:
        name = "tm_plain"
        use_state_management = True


class Ledger(Document):
    label: str
    qty: int
    ratio: float
    paid: bool
    price: Decimal
    aware_at: dt.datetime
    naive_at: dt.datetime

    class Settings:
        name = "tm_ledger"
        use_state_management = True


class Status(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class Ticket(Document):
    title: str
    status: Status

    class Settings:
        name = "tm_tickets"
        use_state_management = True


class Address(BaseModel):
    city: str
    zip: str


class Shop(Document):
    name: str
    tags: list[str]
    meta: dict[str, Any]
    address: Address

    class Settings:
        name = "tm_shops"
        use_state_management = True


class BareNote(Document):
    title: str

    class Settings:
        name = "tm_bare_notes"


class KeepNullsDoc(Document):
    title: str
    note: str | None = None

    class Settings:
        name = "tm_keep_nulls"
        use_state_management = True
        keep_nulls = True


class DropNullsDoc(Document):
    title: str
    note: str | None = None

    class Settings:
        name = "tm_drop_nulls"
        use_state_management = True
        keep_nulls = False


class Crate(Document):
    label: str

    class Settings:
        name = "tm_crates"
        use_soft_delete = True


class Vehicle(Document):
    name: str

    class Settings:
        name = "tm_vehicles"
        is_root = True
        use_state_management = True


class Car(Vehicle):
    doors: int = 4


class ElectricCar(Car):
    battery_kwh: int = 50


class Owner(Document):
    name: str

    class Settings:
        name = "tm_owners"
        use_state_management = True


class Pup(Document):
    name: str
    owner: Link[Owner]

    class Settings:
        name = "tm_pups"
        use_state_management = True


class Item(Document):
    unit_price: int = Field(alias="unitPrice")
    internal_calc: str = Field(default="x", exclude=True)

    class Settings:
        name = "tm_priced"
        use_state_management = True


class Gadget(Document):
    name: str
    price: int = 0

    class Settings:
        name = "tm_gadgets"


class GadgetView(View):
    name: str

    class Settings:
        name = "tm_gadget_view"
        source = Gadget
        pipeline = [{"$match": {"price": {"$gte": 10}}}]


class Reading(Document):
    recorded_at: dt.datetime
    value: float

    class Settings:
        name = "tm_readings"
        timeseries = TimeSeriesConfig(time_field="recorded_at")


MODELS: tuple[type[Document], ...] = (
    Plain,
    Ledger,
    Ticket,
    Shop,
    BareNote,
    KeepNullsDoc,
    DropNullsDoc,
    Crate,
    Vehicle,
    Car,
    ElectricCar,
    Owner,
    Pup,
    Item,
    Gadget,
    Reading,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


async def _only(db: AsyncDatabase[Any], collection: str, **where: Any) -> Any:
    row = await db[collection].find_one(where)
    assert row is not None, (collection, where)
    return row


async def test_adm_13_an_object_id_document_goes_through_every_page(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    saved = await add_document(client, "tm_plain", '{"title": "zebra"}')
    assert saved.status_code == 303
    row = await _only(scratch_db, "tm_plain")
    assert isinstance(row["_id"], ObjectId)
    doc_id = row["_id"]
    page = await client.get(f"/c/tm_plain/d/{doc_id}")
    assert page.status_code == 200
    assert "zebra" in page.text
    found = await client.get(f"/c/tm_plain?f=_id|is|{doc_id}")
    assert found.status_code == 200
    assert "zebra" in found.text
    other = await client.get(f"/c/tm_plain?f=_id|is|{ObjectId()}")
    assert "zebra" not in other.text

    changed = await edit_inline(client, "tm_plain", doc_id, {"title": "yak"})
    assert changed["status"] == "saved", changed
    assert (await _only(scratch_db, "tm_plain"))["title"] == "yak"

    prefilled = await copy_text(client, "tm_plain", doc_id)
    assert json.loads(prefilled)["title"] == "yak"
    copied = await add_document(client, "tm_plain", prefilled)
    assert copied.status_code == 303, copied.text[:500]
    rows = [row async for row in scratch_db["tm_plain"].find()]
    assert len(rows) == 2
    assert {row["title"] for row in rows} == {"yak"}
    assert len({row["_id"] for row in rows}) == 2
    assert all(isinstance(row["_id"], ObjectId) for row in rows)

    gone = await client.post(
        f"/c/tm_plain/d/{doc_id}/delete", data={}, headers=TOKEN
    )
    assert gone.status_code == 303
    assert await scratch_db["tm_plain"].count_documents({}) == 1
    assert await scratch_db["tm_plain"].count_documents({"_id": doc_id}) == 0


async def test_adm_17_decimal_and_both_kinds_of_datetime_keep_their_value(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["tm_ledger"].insert_one(
        {
            "label": "lg-alpha",
            "qty": 3,
            "ratio": 0.5,
            "paid": True,
            "price": Decimal128("12345.6789"),
            "aware_at": AWARE,
            "naive_at": NAIVE,
        }
    )
    row = await _only(scratch_db, "tm_ledger")
    doc_id = row["_id"]
    client = await make_client()
    for view in ("", "?view=table", "?view=json"):
        page = await client.get("/c/tm_ledger" + view)
        assert page.status_code == 200
        assert "12345.6789" in page.text, view
    as_json = await client.get("/c/tm_ledger?view=json")
    assert "2025-06-01 12:30:45.123" in as_json.text
    doc = await client.get(f"/c/tm_ledger/d/{doc_id}")
    assert doc.status_code == 200
    assert "12345.6789" in doc.text
    assert "12:30:45" in doc.text
    assert "08:15:00" in doc.text
    assert "2025-06-01T12:30:45.123Z" in doc.text
    offered = editable_fields(doc.text)
    assert offered["aware_at"]["data-old"] == "2025-06-01 12:30:45.123"
    assert offered["naive_at"]["data-old"] == "2025-06-01 08:15:00"

    async def listed(condition: str) -> bool:
        page = await client.get("/c/tm_ledger", params={"f": condition})
        assert page.status_code == 200, page.text[:300]
        return "lg-alpha" in page.text.split("<main")[-1]

    assert await listed("price|above|12345.6788")
    assert not await listed("price|above|12345.6789")
    assert await listed("price|below|12345.6790")
    assert not await listed("price|below|12345.6789")
    assert await listed("price|is|12345.6789")
    assert not await listed("price|is|12345.6788")
    assert await listed("aware_at|above|2025-06-01T12:30:45Z")
    assert not await listed("aware_at|above|2025-06-01T12:30:45.123Z")
    assert not await listed("aware_at|below|2025-06-01T12:30:45Z")
    assert await listed("aware_at|below|2025-06-01T12:30:45.124Z")
    assert await listed("aware_at|is|2025-06-01T12:30:45.123Z")
    assert not await listed("aware_at|is|2025-06-01T12:30:45Z")
    assert await listed("naive_at|above|2025-06-01T08:14:59")
    assert not await listed("naive_at|above|2025-06-01T08:15:00")
    assert await listed("naive_at|below|2025-06-01T08:15:01")
    assert not await listed("naive_at|below|2025-06-01T08:15:00")
    assert await listed("naive_at|is|2025-06-01T08:15:00")
    assert not await listed("naive_at|is|2025-06-01T08:15:01")

    changed = await edit_inline(
        client,
        "tm_ledger",
        doc_id,
        {
            "label": "lg-beta",
            "qty": "4",
            "ratio": "1.5",
            "paid": "false",
            "price": "99999.0001",
            "aware_at": "2025-07-02 09:30:00.456",
            "naive_at": "2025-07-02 09:30:00",
        },
    )
    assert changed["status"] == "saved", changed
    row = await _only(scratch_db, "tm_ledger")
    assert row["label"] == "lg-beta"
    assert (row["qty"], row["ratio"], row["paid"]) == (4, 1.5, False)
    assert row["price"] == Decimal128("99999.0001")
    assert row["aware_at"].replace(tzinfo=dt.UTC) == dt.datetime(
        2025, 7, 2, 9, 30, 0, 456000, tzinfo=dt.UTC
    )
    assert row["naive_at"] == dt.datetime(2025, 7, 2, 9, 30, 0)
    shown = await client.get("/c/tm_ledger?view=json")
    assert "2025-07-02 09:30:00.456" in shown.text

    inline = {
        "label": ("lg-beta", "lg-gamma"),
        "qty": ("4", "7"),
        "ratio": ("1.5", "2.5"),
        "paid": ("false", "true"),
        "price": ("99999.0001", "5.5000"),
        "aware_at": ("2025-07-02 09:30:00.456", "2025-08-03 10:11:12.789"),
        "naive_at": ("2025-07-02 09:30:00", "2025-09-04 07:08:09.250"),
    }
    for field, (old, new) in inline.items():
        done = await inline_edit(client, "tm_ledger", doc_id, field, old, new)
        assert done["status"] == "saved", (field, done)
    row = await _only(scratch_db, "tm_ledger")
    assert row["label"] == "lg-gamma"
    assert (row["qty"], row["ratio"], row["paid"]) == (7, 2.5, True)
    assert row["price"] == Decimal128("5.5000")
    assert row["aware_at"].replace(tzinfo=dt.UTC) == dt.datetime(
        2025, 8, 3, 10, 11, 12, 789000, tzinfo=dt.UTC
    )
    assert row["naive_at"] == dt.datetime(2025, 9, 4, 7, 8, 9, 250000)
    shown = await client.get("/c/tm_ledger?view=json")
    assert "2025-08-03 10:11:12.789" in shown.text
    assert "2025-09-04 07:08:09.250" in shown.text


async def test_adm_19_an_enum_is_a_choice_and_a_wrong_choice_is_refused(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["tm_tickets"].insert_one({"title": "t", "status": "open"})
    doc_id = (await _only(scratch_db, "tm_tickets"))["_id"]
    client = await make_client()
    page = await client.get(f"/c/tm_tickets/d/{doc_id}")
    options = editable_fields(page.text)["status"]["data-options"]
    assert json.loads(options or "") == ["closed", "open"]

    good = await edit_inline(
        client, "tm_tickets", doc_id, {"status": "closed"}
    )
    assert good["status"] == "saved", good
    assert (await _only(scratch_db, "tm_tickets"))["status"] == "closed"
    page = await client.get(f"/c/tm_tickets/d/{doc_id}")
    assert 'data-field="status" data-old="closed"' in page.text

    bad = await edit_inline(client, "tm_tickets", doc_id, {"status": "bogus"})
    assert bad["status"] == "error"
    assert "status: Input should be 'open' or 'closed'" in " ".join(
        bad["errors"]
    )
    assert (await _only(scratch_db, "tm_tickets"))["status"] == "closed"


async def test_adm_20_nested_values_are_shown_sorted_searched_and_edited(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["tm_shops"].insert_many(
        [
            {
                "name": "North",
                "tags": ["a", "b"],
                "meta": {"k": 1},
                "address": {"city": "Oslo", "zip": "0150"},
            },
            {
                "name": "South",
                "tags": [],
                "meta": {},
                "address": {"city": "Rome", "zip": "00100"},
            },
        ]
    )

    def shop_admin(column: Any, descending: Any) -> type[ModelAdmin]:
        class ShopAdmin(ModelAdmin):
            list_display = [column]
            ordering = [descending]
            search_fields = [column]

        return ShopAdmin

    forms = (
        shop_admin(Shop.address.city, -cast(Any, Shop.address.city)),
        shop_admin("address.city", "-address.city"),
    )
    clients = [await make_client(registry={Shop: admin}) for admin in forms]
    for client in clients:
        table = await client.get("/c/tm_shops?view=table")
        assert table.status_code == 200
        assert "address.city" in table.text
        assert table.text.index("Rome") < table.text.index("Oslo")
        searched = await client.get("/c/tm_shops?q=Oslo")
        assert "North" in searched.text
        assert "South" not in searched.text

    client = clients[-1]
    north = await _only(scratch_db, "tm_shops", name="North")
    base = f"/c/tm_shops/d/{north['_id']}"
    drill = await client.get(f"{base}/in?path=tags")
    assert drill.status_code == 200
    assert (
        f'<a href="/c/tm_shops">tm_shops</a><span aria-hidden="true">/</span>'
        f'\n    <a class="mono" href="{base}">{north["_id"]}</a>'
        f'\n    <span aria-hidden="true">/</span>'
        f'<span class="current-doc mono" aria-current="page">tags</span>'
    ) in drill.text
    deeper = await client.get(f"{base}/in?path=address.city")
    assert f'href="{base}/in?path=address">address</a>' in deeper.text
    assert 'aria-current="page">city</span>' in deeper.text

    changed = await edit_inline(
        client,
        "tm_shops",
        north["_id"],
        {
            "address": json.dumps({"city": "Bergen", "zip": "5003"}),
            "tags": json.dumps(["x", "y", "z"]),
        },
    )
    assert changed["status"] == "saved", changed
    row = await _only(scratch_db, "tm_shops", name="North")
    assert row["address"] == {"city": "Bergen", "zip": "5003"}
    assert row["tags"] == ["x", "y", "z"]

    result = await inline_edit(
        client,
        "tm_shops",
        north["_id"],
        "address",
        json.dumps(row["address"], indent=2),
        json.dumps({"city": "Oslo", "zip": "0150"}),
    )
    assert result["status"] == "saved", result
    result = await inline_edit(
        client,
        "tm_shops",
        north["_id"],
        "tags",
        json.dumps(row["tags"], indent=2),
        json.dumps(["p", "q"]),
    )
    assert result["status"] == "saved", result
    row = await _only(scratch_db, "tm_shops", name="North")
    assert row["address"] == {"city": "Oslo", "zip": "0150"}
    assert row["tags"] == ["p", "q"]


async def test_adm_27_keep_nulls_decides_whether_a_null_is_stored(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()
    for collection in ("tm_keep_nulls", "tm_drop_nulls"):
        saved = await add_document(
            client, collection, '{"title": "t", "note": null}'
        )
        assert saved.status_code == 303, saved.text[:500]
    keep = await _only(scratch_db, "tm_keep_nulls")
    drop = await _only(scratch_db, "tm_drop_nulls")
    assert "note" in keep
    assert keep["note"] is None
    assert "note" not in drop
    for collection, row in (("tm_keep_nulls", keep), ("tm_drop_nulls", drop)):
        for view in ("", "?view=table", "?view=json"):
            page = await client.get(f"/c/{collection}{view}")
            assert page.status_code == 200, (collection, view)
        doc = await client.get(f"/c/{collection}/d/{row['_id']}")
        assert doc.status_code == 200


async def test_adm_29_soft_deleted_rows_hide_come_back_and_stay_unless_allowed(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["tm_crates"].insert_many(
        [
            {"label": "live-crate", "_deleted_at": None},
            {
                "label": "gone-crate",
                "_deleted_at": dt.datetime(2026, 1, 2, tzinfo=dt.UTC),
            },
        ]
    )
    client = await make_client(AdminConfig(key=KEY, allow_hard_delete=False))
    default = await client.get("/c/tm_crates")
    assert "live-crate" in default.text
    assert "gone-crate" not in default.text
    shown = await client.get("/c/tm_crates?deleted=1")
    assert "gone-crate" in shown.text
    assert "doc-deleted" in shown.text

    gone = await _only(scratch_db, "tm_crates", label="gone-crate")
    restored = await client.post(
        f"/c/tm_crates/d/{gone['_id']}/restore", data={}, headers=TOKEN
    )
    assert restored.status_code == 303, restored.text[:400]
    assert (await _only(scratch_db, "tm_crates", label="gone-crate"))[
        "_deleted_at"
    ] is None

    live = await _only(scratch_db, "tm_crates", label="live-crate")
    refused = await client.post(
        f"/c/tm_crates/d/{live['_id']}/delete",
        data={"hard": "1", "confirm_word": "delete"},
        headers=TOKEN,
    )
    assert refused.status_code == 400
    assert "allow_hard_delete" in refused.text
    assert await scratch_db["tm_crates"].count_documents({}) == 2


async def test_adm_33_a_link_to_a_deleted_owner_still_opens_and_edits(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    owner = await Owner(name="Ann").insert()
    rex = await scratch_db["tm_pups"].insert_one(
        {"name": "Rex", "owner": DBRef("tm_owners", owner.id)}
    )
    await scratch_db["tm_owners"].delete_one({"_id": owner.id})
    client = await make_client()
    target = f"/c/tm_owners/d/{owner.id}"
    for view in ("", "?view=table", "?view=json"):
        page = await client.get("/c/tm_pups" + view)
        assert page.status_code == 200, view
        assert f'data-peek="{target}/peek"' in page.text, view
        assert f'href="{target}"' in page.text, view
    page = await client.get(f"/c/tm_pups/d/{rex.inserted_id}")
    assert page.status_code == 200
    assert f'href="{target}"' in page.text
    peek = await client.get(f"/c/tm_pups/d/{rex.inserted_id}/peek")
    assert peek.status_code == 200
    assert f'data-peek="{target}/peek"' in peek.text
    gone = await client.get(target + "/peek")
    assert gone.status_code == 200
    assert "This document no longer exists." in gone.text
    opened = await client.get(target)
    assert opened.status_code == 404
    assert "There is no such document" in opened.text
    changed = await edit_inline(
        client, "tm_pups", rex.inserted_id, {"name": "Rexy"}
    )
    assert changed["status"] == "saved", changed
    row = await _only(scratch_db, "tm_pups")
    assert row["name"] == "Rexy"
    assert row["owner"] == DBRef("tm_owners", owner.id)


async def test_adm_34_an_alias_is_edited_under_its_stored_name(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["tm_priced"].insert_many(
        [{"unitPrice": 5}, {"unitPrice": 9}]
    )

    class ItemAdmin(ModelAdmin):
        list_display = ["unit_price"]
        ordering = ["-unit_price"]

    client = await make_client(registry={Item: ItemAdmin})
    table = await client.get("/c/tm_priced?view=table")
    assert table.status_code == 200
    assert "unitPrice" in table.text
    assert table.text.index(">9<") < table.text.index(">5<")
    row = await _only(scratch_db, "tm_priced", unitPrice=5)
    changed = await edit_inline(
        client, "tm_priced", row["_id"], {"unitPrice": "6"}
    )
    assert changed["status"] == "saved", changed
    inline = await inline_edit(
        client, "tm_priced", row["_id"], "unitPrice", "6", "7"
    )
    assert inline["status"] == "saved", inline
    stored = await _only(scratch_db, "tm_priced", _id=row["_id"])
    assert stored["unitPrice"] == 7
    assert "internal_calc" not in stored
    assert "unit_price" not in stored


async def test_adm_30_a_three_level_family_is_one_page_and_edits_by_its_class(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    class CarAdmin(ModelAdmin):
        pass

    with pytest.raises(ModelAdminError) as on_child:
        await make_client(
            models=[Vehicle, Car, ElectricCar], registry={Car: CarAdmin}
        )
    assert "Car" in str(on_child.value)
    assert on_child.value.beanie_hint

    client = await make_client(models=[Vehicle, Car, ElectricCar])
    classes = {
        "Vehicle": '{"name": "Cart"}',
        "Vehicle.Car": '{"name": "Sedan", "doors": 2}',
        "Vehicle.Car.ElectricCar": '{"name": "Volt", "battery_kwh": 70}',
    }
    for class_id, text in classes.items():
        body = json.loads(text) | {"_class_id": class_id}
        saved = await add_document(client, "tm_vehicles", json.dumps(body))
        assert saved.status_code == 303, (class_id, saved.text[:400])
    page = await client.get("/c/tm_vehicles")
    assert page.status_code == 200
    for name in ("Cart", "Sedan", "Volt"):
        assert name in page.text
    only = await client.get(
        "/c/tm_vehicles?f=_class_id|is|Vehicle.Car.ElectricCar"
    )
    assert "Volt" in only.text
    assert "Sedan" not in only.text
    assert "Cart" not in only.text

    volt = await _only(scratch_db, "tm_vehicles", name="Volt")
    assert volt["_class_id"] == "Vehicle.Car.ElectricCar"
    refused = await edit_inline(
        client, "tm_vehicles", volt["_id"], {"battery_kwh": "lots"}
    )
    assert refused["status"] == "error"
    changed = await edit_inline(
        client,
        "tm_vehicles",
        volt["_id"],
        {"battery_kwh": "90", "name": "Volt2"},
    )
    assert changed["status"] == "saved", changed
    volt = await _only(scratch_db, "tm_vehicles", name="Volt2")
    assert (volt["battery_kwh"], volt["_class_id"]) == (
        90,
        "Vehicle.Car.ElectricCar",
    )

    copy = await client.get(f"/c/tm_vehicles/new?copy={volt['_id']}")
    assert copy.status_code == 200
    assert "battery_kwh" in copy.text
    assert "Vehicle.Car.ElectricCar" in copy.text
