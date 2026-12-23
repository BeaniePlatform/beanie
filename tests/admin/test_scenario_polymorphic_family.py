"""A root and its children in the panel: one page, the options of the root, a page by class."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import ModelAdminError
from beanie.platform.admin import ModelAdmin
from tests.support.admin_flow import add_document, edit_inline
from tests.support.database import init_on

pytestmark = pytest.mark.scenario


class Vehicle(Document):
    name: str

    class Settings:
        name = "pf_vehicles"
        is_root = True
        use_state_management = True


class Car(Vehicle):
    doors: int = 4


class Truck(Vehicle):
    axles: int = 2


class ElectricCar(Car):
    battery_kwh: int = 50


class VehicleAdmin(ModelAdmin):
    list_display = ["name", "battery_kwh"]


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(
        scratch_db, Vehicle, Car, Truck, ElectricCar, skip_indexes=True
    )
    return (Vehicle, Car, ElectricCar)


def _chips(page: str) -> dict[str, str]:
    return {
        text: html.unescape(href)
        for href, text in re.findall(
            r'<a class="chip" href="([^"]*)">([^<]*)</a>', page
        )
    }


async def test_adm_30_the_options_of_the_root_serve_the_family_and_each_class_has_its_chip(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client(registry={Vehicle: VehicleAdmin})
    made: dict[str, dict[str, Any]] = {
        "Vehicle": {"name": "Cart"},
        "Vehicle.Car": {"name": "Sedan", "doors": 2},
        "Vehicle.Car.ElectricCar": {"name": "Volt", "battery_kwh": 70},
    }
    for class_id, body in made.items():
        saved = await add_document(
            client, "pf_vehicles", json.dumps(body | {"_class_id": class_id})
        )
        assert saved.status_code == 303, (class_id, saved.text[:300])

    home = await client.get("/")
    assert set(re.findall(r'href="/c/([^"/?]+)', home.text)) == {"pf_vehicles"}
    page = await client.get("/c/pf_vehicles")
    # the option of the root names a field of a child, and the page takes it
    assert "battery_kwh" in page.text
    chips = _chips(page.text)
    assert list(chips) == list(made)
    names = {
        "Vehicle": "Cart",
        "Vehicle.Car": "Sedan",
        "Vehicle.Car.ElectricCar": "Volt",
    }
    for class_id, href in chips.items():
        only = await client.get(href)
        assert only.status_code == 200
        for other_id, name in names.items():
            assert (name in only.text) is (other_id == class_id), (
                class_id,
                name,
            )

    # the edit of a child keeps its class and its own fields
    volt = await client.get(
        "/c/pf_vehicles?f=_class_id|is|Vehicle.Car.ElectricCar"
    )
    ident = re.search(r"/c/pf_vehicles/d/([0-9a-f]{24})", volt.text)
    assert ident is not None
    changed = await edit_inline(
        client, "pf_vehicles", ident.group(1), {"battery_kwh": "90"}
    )
    assert changed["status"] == "saved", changed
    stored = await scratch_db["pf_vehicles"].find_one(
        {"name": "Volt", "_class_id": "Vehicle.Car.ElectricCar"}
    )
    assert stored is not None
    assert stored["battery_kwh"] == 90


async def test_adm_30_a_panel_of_a_child_and_its_child_has_one_page_and_two_siblings_are_refused(
    make_client: Callable[..., Any],
) -> None:
    # no root: the child above the others is the page, and it still starts
    client = await make_client(models=[Car, ElectricCar])
    home = await client.get("/")
    assert set(re.findall(r'href="/c/([^"/?]+)', home.text)) == {"pf_vehicles"}

    # two classes that neither holds the other: nothing to choose from
    with pytest.raises(ModelAdminError) as refused:
        await make_client(models=[Car, Truck])
    assert refused.value.beanie_hint == (
        "Add the root Vehicle of the family to the panel."
    )
    assert "no one class is above all of them" in str(refused.value)
