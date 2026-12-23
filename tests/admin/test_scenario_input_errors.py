"""What the panel does with input it cannot accept: duplicate keys, hidden fields, rows already broken."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

import pytest
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import Indexed
from beanie.platform.admin import ModelAdmin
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


class Part(Document):
    sku: Annotated[str, Indexed(unique=True)]
    qty: int = 0

    class Settings:
        name = "ie_parts"
        use_state_management = True


class Shelf(Document):
    title: str
    qty: int = Field(ge=0)

    class Settings:
        name = "ie_shelves"
        use_state_management = True
        use_soft_delete = True


class Tool(Document):
    name: str
    price: int = 0
    secret_note: str = ""

    class Settings:
        name = "ie_tools"
        use_state_management = True


class ToolAdmin(ModelAdmin):
    exclude = ["secret_note"]


class Vehicle(Document):
    name: str

    class Settings:
        name = "ie_vehicles"
        is_root = True
        use_state_management = True


class Car(Vehicle):
    doors: int = 4


class ElectricCar(Car):
    battery_kwh: int = 50


MODELS: tuple[type[Document], ...] = (
    Part,
    Shelf,
    Tool,
    Vehicle,
    Car,
    ElectricCar,
)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS)
    return MODELS


async def test_adm_56_a_second_document_with_a_taken_unique_value_is_refused_on_every_path(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["ie_parts"].insert_many(
        [{"sku": "SKU-1", "qty": 1}, {"sku": "SKU-2", "qty": 2}]
    )
    first = await scratch_db["ie_parts"].find_one({"sku": "SKU-1"})
    second = await scratch_db["ie_parts"].find_one({"sku": "SKU-2"})
    assert first is not None
    assert second is not None
    before = [d async for d in scratch_db["ie_parts"].find().sort("sku")]
    client = await make_client(models=[Part])

    created = await add_document(client, "ie_parts", '{"sku": "SKU-1"}')
    assert created.status_code == 400
    assert "the database refused the request" in notice_of(created.text)

    duplicate = await add_document(
        client, "ie_parts", await copy_text(client, "ie_parts", first["_id"])
    )
    assert duplicate.status_code == 400
    assert "the database refused the request" in notice_of(duplicate.text)

    edited = await edit_inline(
        client, "ie_parts", second["_id"], {"sku": "SKU-1"}
    )
    assert edited["status"] == "error"
    assert "the database refused the request (DuplicateKey, code 11000)" in (
        " ".join(edited["errors"])
    )

    inline = await inline_edit(
        client, "ie_parts", second["_id"], "sku", "SKU-2", "SKU-1"
    )
    assert inline["status"] == "error"
    assert (
        "the database refused the request (DuplicateKey, code 11000)"
        in (inline["errors"][0])
    )
    after = [d async for d in scratch_db["ie_parts"].find().sort("sku")]
    assert after == before


async def test_adm_57_a_field_the_panel_hides_or_a_class_value_cannot_be_changed_by_hand(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    tool_id = (
        await scratch_db["ie_tools"].insert_one(
            {"name": "Anvil", "price": 3, "secret_note": "x"}
        )
    ).inserted_id
    volt_id = (
        await scratch_db["ie_vehicles"].insert_one(
            {
                "name": "Volt",
                "doors": 4,
                "battery_kwh": 60,
                "_class_id": "Vehicle.Car.ElectricCar",
            }
        )
    ).inserted_id
    client = await make_client(
        models=[Tool, Vehicle, Car, ElectricCar], registry={Tool: ToolAdmin}
    )
    stored_tool = await scratch_db["ie_tools"].find_one({"_id": tool_id})
    stored_volt = await scratch_db["ie_vehicles"].find_one({"_id": volt_id})

    hidden = await inline_edit(
        client, "ie_tools", tool_id, "secret_note", "x", "hacked"
    )
    assert hidden["status"] == "error"
    assert hidden["errors"] == [
        "secret_note: this field cannot be changed here"
    ]

    page = await client.get(f"/c/ie_tools/d/{tool_id}")
    assert 'data-field="secret_note"' not in page.text
    assert await scratch_db["ie_tools"].find_one({"_id": tool_id}) == (
        stored_tool
    )

    klass = await inline_edit(
        client,
        "ie_vehicles",
        volt_id,
        "_class_id",
        "Vehicle.Car.ElectricCar",
        "Vehicle",
    )
    assert klass["status"] == "error"
    assert klass["errors"] == ["_class_id: this field cannot be changed here"]
    assert await scratch_db["ie_vehicles"].find_one({"_id": volt_id}) == (
        stored_volt
    )


async def test_adm_66_a_row_that_breaks_the_model_is_shown_and_can_be_deleted_and_restored(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    broken = {"title": 7, "qty": -5, "stray": 1}
    shelf_id = (
        await scratch_db["ie_shelves"].insert_one(dict(broken))
    ).inserted_id
    client = await make_client(models=[Shelf])

    listed = await client.get("/c/ie_shelves")
    assert listed.status_code == 200
    assert "stray" in listed.text
    opened = await client.get(f"/c/ie_shelves/d/{shelf_id}")
    assert opened.status_code == 200
    assert "stray" in opened.text

    inline = await inline_edit(
        client, "ie_shelves", shelf_id, "qty", "-5", "3"
    )
    assert inline["status"] == "error"
    assert inline["errors"] == ["title: Input should be a valid string"]
    assert await scratch_db["ie_shelves"].find_one({"_id": shelf_id}) == {
        "_id": shelf_id,
        **broken,
    }

    gone = await client.post(
        f"/c/ie_shelves/d/{shelf_id}/delete", data={}, headers=TOKEN
    )
    assert gone.status_code == 303
    soft = await scratch_db["ie_shelves"].find_one({"_id": shelf_id})
    assert soft is not None
    assert soft["_deleted_at"] is not None
    assert (soft["title"], soft["qty"], soft["stray"]) == (7, -5, 1)
    back = await client.post(
        f"/c/ie_shelves/d/{shelf_id}/restore", data={}, headers=TOKEN
    )
    assert back.status_code == 303
    restored = await scratch_db["ie_shelves"].find_one({"_id": shelf_id})
    assert restored == {"_id": shelf_id, **broken, "_deleted_at": None}
