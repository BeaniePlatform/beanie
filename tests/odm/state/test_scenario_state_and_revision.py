"""Scenario tests for state management, revision rotation, rollback, refresh,
nested null clearing with keep_nulls=False, and state-management-off behavior
(odm-core.md ODM-08, ODM-26, ODM-29)."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import StateManagementOffError
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Account(Document):
    balance: int
    label: str

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        use_revision = True


class DimensionsPart(BaseModel):
    width: int | None = None
    height: int | None = None


class Parcel(Document):
    weight: int | None = None
    size: DimensionsPart
    boxes: list[DimensionsPart]

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        keep_nulls = False


class PlainParcel(Document):
    weight: int


async def test_state_management_save_changes_revision_rollback_and_refresh():
    async with init(Account):
        account = await Account(balance=100, label="open").insert()
        raw_initial = await Account.find_one(Account.id == account.id).raw()
        assert raw_initial is not None
        initial_revision = raw_initial["_revision_id"]
        assert initial_revision is not None

        account.balance = 150
        assert account.beanie_state.is_changed is True
        assert account.beanie_state.changes() == {"balance": 150}

        await account.save_changes()
        assert account.beanie_state.is_changed is False
        assert account.beanie_state.previous_changes() == {"balance": 150}

        raw_after_save = await Account.find_one(Account.id == account.id).raw()
        assert raw_after_save is not None
        assert raw_after_save["_revision_id"] != initial_revision
        assert raw_after_save["balance"] == 150
        assert raw_after_save["label"] == "open"

        account.label = "tmp"
        assert account.beanie_state.is_changed is True
        account.beanie_state.rollback()
        assert account.label == "open"
        assert account.beanie_state.is_changed is False

        await Account.find_one(Account.id == account.id).update(
            Set({Account.balance: 275})
        )
        await account.refresh()
        assert account.balance == 275
        assert account.label == "open"
        assert account.beanie_state.is_changed is False


async def test_state_management_keep_nulls_false_nested_and_list_clear():
    async with init(Parcel):
        parcel = await Parcel(
            weight=1,
            size=DimensionsPart(width=1, height=2),
            boxes=[DimensionsPart(width=1, height=2)],
        ).insert()

        parcel.weight = None
        parcel.size.width = None
        parcel.boxes[0].height = None
        await parcel.save_changes()

        assert parcel.beanie_state.previous_changes() == {
            "weight": None,
            "size.width": None,
            "boxes": [{"width": 1}],
        }

        raw_row = await Parcel.find_one(Parcel.id == parcel.id).raw()
        assert raw_row is not None
        assert "weight" not in raw_row
        assert "width" not in raw_row["size"]
        assert raw_row["size"]["height"] == 2
        assert raw_row["boxes"] == [{"width": 1}]

        reloaded = await Parcel.get(parcel.id)
        assert reloaded is not None
        assert reloaded.weight is None
        assert reloaded.size.width is None
        assert reloaded.size.height == 2
        assert reloaded.boxes == [DimensionsPart(width=1, height=None)]


async def test_state_management_off_allows_save_and_refuses_state_operations():
    expected_hint = (
        "Set use_state_management = True in the Settings of the class."
    )
    async with init(PlainParcel):
        parcel = await PlainParcel(weight=1).save()
        parcel.weight = 2
        await parcel.save()

        reloaded = await PlainParcel.get(parcel.id)
        assert reloaded is not None
        assert reloaded.weight == 2

        with pytest.raises(StateManagementOffError) as prop_caught:
            _ = parcel.beanie_state.is_changed
        assert prop_caught.value.beanie_hint == expected_hint

        with pytest.raises(StateManagementOffError) as save_caught:
            await parcel.save_changes()
        assert save_caught.value.beanie_hint == expected_hint
