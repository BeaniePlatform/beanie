"""Feature tests for class-key write guards across query/object updates and MCP Toolbox."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import PolicyError
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

CREATURES = "guard_creatures"
VEHICLES = "guard_vehicles"
FLEXIBLE_VEHICLES = "guard_flexible_vehicles"
PLAIN_NOTES = "guard_plain_notes"


class Creature(Document):
    name: str = ""

    class Settings:
        name = CREATURES
        is_root = True
        use_soft_delete = True


class Hound(Creature):
    barks: bool = False


class Feline(Creature):
    lives: int = 9


class Vehicle(Document):
    label: str = ""

    class Settings:
        name = VEHICLES
        is_root = True
        class_key = "kind"


class Sedan(Vehicle):
    doors: int = 4


class FlexibleVehicle(Document):
    model_config = ConfigDict(extra="allow")

    label: str = ""

    class Settings:
        name = FLEXIBLE_VEHICLES
        is_root = True
        class_key = "kind"


class FlexibleTruck(FlexibleVehicle):
    axles: int = 2


class PlainNote(Document):
    title: str = ""
    status: str = "draft"

    class Settings:
        name = PLAIN_NOTES


def _assert_class_key_refusal(
    message: str, hint: str | None, key: str
) -> None:
    lowered = message.lower()
    assert key in message, f"expected key {key!r} in error: {message!r}"
    assert "class key" in lowered, (
        f"expected explicit class-key refusal message, got: {message!r}"
    )
    assert "cannot be changed" in lowered, (
        f"expected explicit class-key refusal message, got: {message!r}"
    )
    assert hint, f"expected non-empty hint for class-key refusal: {message!r}"
    hint_lower = hint.lower()
    assert key in hint, f"expected hint naming {key!r}, got: {hint!r}"
    assert "leave" in hint_lower or "remove" in hint_lower, (
        f"expected actionable hint naming {key!r}, got: {hint!r}"
    )


@pytest.fixture
async def creature_env() -> AsyncIterator[
    tuple[AsyncDatabase[Any], DataService, DataService]
]:
    async with scratch_database("class_key_guard") as db:
        await init_on(
            db,
            Creature,
            Hound,
            Feline,
            Vehicle,
            Sedan,
            FlexibleVehicle,
            FlexibleTruck,
            PlainNote,
        )
        models: dict[str, type[Document]] = {
            CREATURES: Creature,
            VEHICLES: Vehicle,
            FLEXIBLE_VEHICLES: FlexibleVehicle,
            PLAIN_NOTES: PlainNote,
        }
        editor = DataService(
            db,
            Policy(mode=Mode.NO_DELETE),
            audit=MemoryAudit(),
            models=models,
        )
        full = DataService(
            db,
            Policy(mode=Mode.FULL),
            audit=MemoryAudit(),
            models=models,
        )
        yield db, editor, full


@pytest.mark.parametrize(
    "update",
    [
        {"$set": {"_class_id": "Nothing.AtAll"}},
        {"$set": {"_class_id": "Creature.Feline"}},
        {"$unset": {"_class_id": ""}},
        {"$rename": {"_class_id": "former_class"}},
        {"$rename": {"name": "_class_id"}},
        {"$setOnInsert": {"_class_id": "Creature.Feline"}},
        {"$set": {"_class_id.nested": "bad"}},
        {"$min": {"_class_id": "A"}},
        {"$max": {"_class_id": "Z"}},
    ],
)
@pytest.mark.parametrize("many", [False, True])
async def test_query_update_refuses_mutating_class_key_under_every_operator(
    creature_env: tuple[AsyncDatabase[Any], DataService, DataService],
    update: dict[str, Any],
    many: bool,
) -> None:
    db, editor, full = creature_env
    await Hound(name="rex", barks=True).insert()
    await Hound(name="spot", barks=False).insert()

    for service in (editor, full):
        for dry_run in (False, True):
            with pytest.raises(PolicyError) as error:
                await service.update(
                    CREATURES,
                    {"name": "rex"},
                    update,
                    many=many,
                    dry_run=dry_run,
                )
            _assert_class_key_refusal(
                str(error.value), error.value.beanie_hint, "_class_id"
            )

    rows = {row["name"]: row async for row in db[CREATURES].find({})}
    assert rows["rex"]["_class_id"] == "Creature.Hound"
    assert rows["rex"]["barks"] is True
    assert rows["spot"]["_class_id"] == "Creature.Hound"


@pytest.mark.parametrize(
    "update",
    [
        {"$set": {"kind": "Nothing.AtAll"}},
        {"$unset": {"kind": ""}},
        {"$rename": {"kind": "old_kind"}},
        {"$rename": {"label": "kind"}},
        {"$setOnInsert": {"kind": "Vehicle.Sedan"}},
        {"$set": {"kind.nested": "bad"}},
    ],
)
async def test_query_update_refuses_mutating_custom_class_key(
    creature_env: tuple[AsyncDatabase[Any], DataService, DataService],
    update: dict[str, Any],
) -> None:
    db, editor, _ = creature_env
    await Sedan(label="civic", doors=4).insert()

    for dry_run in (False, True):
        with pytest.raises(PolicyError) as error:
            await editor.update(
                VEHICLES, {"label": "civic"}, update, dry_run=dry_run
            )
        _assert_class_key_refusal(
            str(error.value), error.value.beanie_hint, "kind"
        )

    row = await db[VEHICLES].find_one({"label": "civic"})
    assert row is not None
    assert row["kind"] == "Vehicle.Sedan"


@pytest.mark.parametrize("dry_run", [False, True])
async def test_object_change_refuses_mutating_default_and_custom_class_key(
    creature_env: tuple[AsyncDatabase[Any], DataService, DataService],
    dry_run: bool,
) -> None:
    db, editor, _ = creature_env
    await Hound(name="rex", barks=True).insert()
    await Sedan(label="civic", doors=4).insert()
    await FlexibleTruck(label="hauler", axles=3).insert()

    with pytest.raises(PolicyError) as default_error:
        await editor.change(
            CREATURES,
            {"name": "rex"},
            {"_class_id": "Creature.Feline"},
            dry_run=dry_run,
        )
    _assert_class_key_refusal(
        str(default_error.value), default_error.value.beanie_hint, "_class_id"
    )

    with pytest.raises(PolicyError) as custom_error:
        await editor.change(
            VEHICLES,
            {"label": "civic"},
            {"kind": "Vehicle.Other"},
            dry_run=dry_run,
        )
    _assert_class_key_refusal(
        str(custom_error.value), custom_error.value.beanie_hint, "kind"
    )

    with pytest.raises(PolicyError) as flexible_error:
        await editor.change(
            FLEXIBLE_VEHICLES,
            {"label": "hauler"},
            {"kind": "FlexibleVehicle.Other"},
            dry_run=dry_run,
        )
    _assert_class_key_refusal(
        str(flexible_error.value), flexible_error.value.beanie_hint, "kind"
    )

    hound_row = await db[CREATURES].find_one({"name": "rex"})
    assert hound_row is not None
    assert hound_row["_class_id"] == "Creature.Hound"
    sedan_row = await db[VEHICLES].find_one({"label": "civic"})
    assert sedan_row is not None
    assert sedan_row["kind"] == "Vehicle.Sedan"
    truck_row = await db[FLEXIBLE_VEHICLES].find_one({"label": "hauler"})
    assert truck_row is not None
    assert truck_row["kind"] == "FlexibleVehicle.FlexibleTruck"


async def test_toolbox_change_refuses_class_key_mutation_and_keeps_row_visible(
    creature_env: tuple[AsyncDatabase[Any], DataService, DataService],
) -> None:
    db, editor, _ = creature_env
    await Hound(name="rex", barks=True).insert()
    box = Toolbox(
        editor,
        models={"Creature": Creature, "Hound": Hound, "Feline": Feline},
    )

    refused = await box.call(
        "change",
        {
            "way": "query",
            "step": "update",
            "collection": CREATURES,
            "filter": {"name": "rex"},
            "update": {"$set": {"_class_id": "Nothing.AtAll"}},
        },
    )
    assert refused["ok"] is False
    _assert_class_key_refusal(
        str(refused.get("error", "")),
        refused.get("hint"),
        "_class_id",
    )

    visible = await box.call(
        "query",
        {"collection": CREATURES, "limit": 10},
    )
    assert visible["ok"] is True, visible
    assert visible["count"] == 1
    row = await db[CREATURES].find_one({"name": "rex"})
    assert row is not None
    assert row["_class_id"] == "Creature.Hound"


async def test_normal_updates_on_inheritance_and_plain_models_succeed(
    creature_env: tuple[AsyncDatabase[Any], DataService, DataService],
) -> None:
    db, editor, _ = creature_env
    await Hound(name="rex", barks=True).insert()
    await Sedan(label="civic", doors=4).insert()
    await PlainNote(title="hello", status="draft").insert()

    hound_query = await editor.update(
        CREATURES, {"name": "rex"}, {"$set": {"barks": False}}
    )
    assert hound_query.affected == 1
    hound_obj = await editor.change(
        CREATURES, {"name": "rex"}, {"barks": True}
    )
    assert hound_obj.affected == 1
    hound_row = await db[CREATURES].find_one({"name": "rex"})
    assert hound_row is not None
    assert hound_row["_class_id"] == "Creature.Hound"
    assert hound_row["barks"] is True

    sedan_query = await editor.update(
        VEHICLES, {"label": "civic"}, {"$set": {"doors": 2, "label": "kind"}}
    )
    assert sedan_query.affected == 1
    sedan_obj = await editor.change(
        VEHICLES, {"label": "kind"}, {"doors": 5}
    )
    assert sedan_obj.affected == 1
    sedan_row = await db[VEHICLES].find_one({"label": "kind"})
    assert sedan_row is not None
    assert sedan_row["kind"] == "Vehicle.Sedan"
    assert sedan_row["doors"] == 5

    plain_updated = await editor.update(
        PLAIN_NOTES,
        {"title": "hello"},
        {"$set": {"status": "published"}},
    )
    assert plain_updated.affected == 1
    plain_row = await db[PLAIN_NOTES].find_one({"title": "hello"})
    assert plain_row is not None
    assert plain_row["status"] == "published"
