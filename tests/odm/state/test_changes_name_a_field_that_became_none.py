"""A field that became None is named in the report of changes.

With keep_nulls off the stored document leaves a None field out, so the
snapshot of the document lost a key. The report of `beanie_state.changes()` and
`beanie_state.previous_changes()` must still say `{field: None}` and nothing
else; the write path (`save_changes`) keeps writing as before.
"""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from tests.support.database import init

pytestmark = pytest.mark.feature


class Dimensions(BaseModel):
    width: int | None = None
    height: int | None = None


class Parcel(Document):
    # a field that is dropped from the row comes back as its default, so the
    # fields that the tests set to None have None as their default
    weight: int | None = None
    volume: int | None = None
    renamed: int | None = Field(default=None, alias="rn")
    size: Dimensions | None = None
    boxes: list[Dimensions] = Field(default_factory=list)
    stock: dict[str, int] = Field(default_factory=dict)

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        keep_nulls = False


class NullableParcel(Document):
    weight: int | None = None
    volume: int | None = 2
    size: Dimensions | None = None
    boxes: list[Dimensions] = Field(default_factory=list)
    stock: dict[str, int] = Field(default_factory=dict)

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class ReplacingParcel(Document):
    weight: int | None = None
    size: Dimensions | None = None

    class Settings:
        use_state_management = True
        state_management_save_previous = True
        state_management_replace_objects = True
        keep_nulls = False


@pytest.fixture
async def database():
    async with init(Parcel, NullableParcel, ReplacingParcel) as database:
        yield database


# beanie_state.previous_changes(), after a save


async def test_three_fields_set_to_none_at_once_are_the_three_names(database):
    doc = await Parcel(
        weight=1,
        size=Dimensions(width=1, height=2),
        boxes=[Dimensions(width=1, height=2)],
    ).insert()
    doc.weight = None
    doc.size.width = None
    doc.boxes[0].height = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {
        "weight": None,
        "size.width": None,
        "boxes": [{"width": 1}],
    }


async def test_a_nested_model_set_to_none_is_one_name(database):
    doc = await Parcel(size=Dimensions(width=1)).insert()
    doc.size = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"size": None}


async def test_an_aliased_field_is_named_by_its_stored_name(database):
    doc = await Parcel(rn=3).insert()
    doc.renamed = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"rn": None}


async def test_the_unchanged_fields_are_not_listed(database):
    doc = await Parcel(weight=1).insert()
    doc.weight = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"weight": None}
    assert doc.beanie_state.previous_changes() == {"weight": None}


async def test_the_new_list_is_reported_whole_when_a_field_of_an_item_goes(
    database,
):
    doc = await Parcel(
        boxes=[
            Dimensions(width=1, height=2),
            Dimensions(width=3, height=4),
        ]
    ).insert()
    doc.boxes[1].width = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {
        "boxes": [{"width": 1, "height": 2}, {"height": 4}]
    }


async def test_a_key_removed_from_a_dict_field_is_named_as_none(database):
    doc = await Parcel(stock={"k": 1, "m": 2}).insert()
    del doc.stock["k"]
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"stock.k": None}


async def test_a_field_that_stays_none_is_not_listed(database):
    doc = await Parcel(weight=None).insert()
    doc.volume = 10
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"volume": 10}


async def test_a_field_that_goes_from_none_to_a_value_is_listed(database):
    doc = await Parcel(weight=None).insert()
    doc.weight = 5
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"weight": 5}


async def test_the_second_save_in_a_row_reports_only_the_second_change(
    database,
):
    doc = await Parcel(weight=1, volume=2).insert()
    doc.weight = None
    await doc.save_changes()
    doc.volume = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"volume": None}


async def test_the_report_has_the_vanished_names_after_the_changed_ones(
    database,
):
    doc = await Parcel(weight=1).insert()
    doc.weight = None
    doc.volume = 7
    await doc.save_changes()

    assert list(doc.beanie_state.previous_changes()) == ["volume", "weight"]


async def test_replace_objects_names_a_nested_model_that_became_none(database):
    doc = await ReplacingParcel(size=Dimensions(width=1, height=2)).insert()
    doc.size = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"size": None}


async def test_replace_objects_writes_a_changed_nested_model_whole(database):
    doc = await ReplacingParcel(size=Dimensions(width=1, height=2)).insert()
    doc.size.width = None
    await doc.save_changes()

    assert doc.beanie_state.previous_changes() == {"size": {"height": 2}}


# beanie_state.changes(), before a save


async def test_changes_names_a_field_set_to_none_before_the_save(database):
    doc = await Parcel(weight=1, size=Dimensions(width=1, height=2)).insert()
    doc.weight = None
    doc.size.width = None

    assert doc.beanie_state.changes() == {"weight": None, "size.width": None}


async def test_changes_of_a_clean_document_is_empty_with_keep_nulls_off(
    database,
):
    doc = await Parcel().insert()

    assert doc.beanie_state.changes() == {}


# PIN NO VALUE (F11): see above.
async def test_changes_names_a_removed_dict_key_before_the_save(database):
    doc = await Parcel(stock={"k": 1}).insert()
    del doc.stock["k"]

    assert doc.beanie_state.changes() == {"stock.k": None}


# the write path does not change


async def test_save_changes_still_removes_the_fields_from_the_row(database):
    doc = await Parcel(
        weight=1,
        volume=2,
        size=Dimensions(width=1, height=2),
        stock={"k": 1, "m": 2},
    ).insert()
    doc.weight = None
    doc.size.width = None
    del doc.stock["k"]
    await doc.save_changes()

    row = await Parcel.get_pymongo_collection().find_one({"_id": doc.id})
    assert "weight" not in row
    assert row["size"] == {"height": 2}
    assert row["stock"] == {"m": 2}
    assert row["volume"] == 2


async def test_save_changes_after_a_report_is_the_same_as_without_asking(
    database,
):
    doc = await Parcel(weight=1).insert()
    doc.weight = None
    assert doc.beanie_state.changes() == {"weight": None}
    await doc.save_changes()

    row = await Parcel.get_pymongo_collection().find_one({"_id": doc.id})
    assert "weight" not in row
    assert doc.beanie_state.changes() == {}


# keep_nulls on is not touched


async def test_keep_nulls_on_reports_as_before(database):
    doc = await NullableParcel(
        weight=1,
        size=Dimensions(width=1, height=2),
        boxes=[Dimensions(width=1, height=2)],
    ).insert()
    doc.weight = None
    doc.size.width = None
    doc.boxes[0].height = None
    await doc.save_changes()

    expected = {
        "weight": None,
        "size.width": None,
        "boxes": [{"width": 1, "height": None}],
    }
    assert doc.beanie_state.previous_changes() == expected


async def test_keep_nulls_on_names_a_removed_dict_key_as_none_too(database):
    doc = await NullableParcel(stock={"k": 1, "m": 2}).insert()
    del doc.stock["k"]

    assert doc.beanie_state.changes() == {"stock.k": None}
    await doc.save_changes()
    stored = await NullableParcel.get_pymongo_collection().find_one(
        {"_id": doc.id}
    )
    assert stored["stock"] == {"m": 2}
