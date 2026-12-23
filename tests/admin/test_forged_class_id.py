"""A class value nobody has, typed into a new document or sent to an edit, is refused with a hint and writes nothing."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from tests.support.admin_flow import inline_edit, notice_of, token_of
from tests.support.database import init_on

pytestmark = pytest.mark.feature


class Owner(Document):
    name: str

    class Settings:
        name = "fc_owners"


class Vehicle(Document):
    name: str

    class Settings:
        name = "fc_vehicles"
        is_root = True
        use_state_management = True


class Car(Vehicle):
    doors: int = 4


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, Owner, Vehicle, Car, skip_indexes=True)
    return (Owner, Vehicle, Car)


@pytest.mark.parametrize("forged", ["Bogus", "Owner", 5, ["a"]])
async def test_a_new_document_with_a_class_value_nobody_has_is_refused(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    forged: Any,
) -> None:
    client = await make_client()
    text = json.dumps({"name": "x", "_class_id": forged})
    answer = await client.post(
        "/c/fc_vehicles/new/save",
        data={"mode": "json", "document": text},
        headers=token_of(client),
    )
    assert answer.status_code == 400
    shown = notice_of(answer.text)
    assert "_class_id" in shown
    assert "Vehicle.Car" in shown
    assert await scratch_db["fc_vehicles"].count_documents({}) == 0


@pytest.mark.parametrize("forged", ["Bogus", "Owner", 5])
async def test_an_edit_that_forges_the_class_value_is_refused_and_changes_nothing(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    forged: Any,
) -> None:
    stored = await scratch_db["fc_vehicles"].insert_one(
        {"name": "a", "doors": 2, "_class_id": "Vehicle.Car"}
    )
    before = await scratch_db["fc_vehicles"].find_one(
        {"_id": stored.inserted_id}
    )
    client = await make_client()
    answer = await inline_edit(
        client,
        "fc_vehicles",
        stored.inserted_id,
        "_class_id",
        "Vehicle.Car",
        str(forged),
    )
    assert answer["status"] == "error"
    assert (
        await scratch_db["fc_vehicles"].find_one({"_id": stored.inserted_id})
        == before
    )
