"""A field of a model stored under the name `id` keeps that name in the row,
next to the `_id` of the document, and is read back into the field: the stored
`id` is never taken for the id of the document."""

import pytest
from bson import ObjectId
from pydantic import AliasChoices, BaseModel, Field

from beanie import Document
from beanie.documents import MergeStrategy
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Coded(Document):
    code: int = Field(alias="id")


class StatefulCoded(Document):
    code: int = Field(alias="id")
    name: str = ""

    class Settings:
        use_state_management = True


class ChangeTracked(Document):
    code: int = Field(alias="id")
    name: str = ""

    class Settings:
        use_state_management = True
        state_management_save_previous = True


class CodedChild(Coded):
    note: str = ""


class ReadOnlyAlias(Document):
    code: int = Field(validation_alias="id")


class ChoiceAlias(Document):
    code: int = Field(alias="x", validation_alias=AliasChoices("id", "x"))


class OwnReadId(Document):
    code: int = Field(alias="id")
    id: BeanieObjectId | None = Field(
        default=None, validation_alias=AliasChoices("ident", "_id")
    )


class NeverInitialised(Document):
    code: int = Field(alias="id")


class Plain(Document):
    name: str = ""


class Seat(BaseModel):
    id: int
    label: str = ""


class Hall(Document):
    seat: Seat


@pytest.fixture
async def database():
    async with init(
        Coded,
        StatefulCoded,
        ChangeTracked,
        Plain,
        Hall,
    ) as database:
        yield database


async def test_the_row_holds_the_document_id_and_the_field_apart(database):
    coded = await Coded(code=3).insert()

    assert await Coded.get_pymongo_collection().find_one() == {
        "_id": coded.id,
        "id": 3,
    }


async def test_find_one_reads_the_stored_id_into_the_field(database):
    inserted = await Coded(code=3).insert()

    found = await Coded.find_one()

    assert found is not None
    assert (found.id, found.code) == (inserted.id, 3)


async def test_get_reads_the_stored_id_into_the_field(database):
    inserted = await Coded(code=3).insert()

    found = await Coded.get(inserted.id)

    assert found is not None
    assert (found.id, found.code) == (inserted.id, 3)


async def test_to_list_reads_every_row(database):
    await Coded(code=2).insert()
    await Coded(code=1).insert()

    found = await Coded.find_all().to_list()

    assert sorted(item.code for item in found) == [1, 2]
    assert all(item.id is not None for item in found)


async def test_sort_by_the_field_orders_by_the_stored_id(database):
    for code in (2, 3, 1):
        await Coded(code=code).insert()

    by_field = await Coded.find_all().sort(Coded.code).to_list()
    by_text = await Coded.find_all().sort("-id").to_list()

    assert [item.code for item in by_field] == [1, 2, 3]
    assert [item.code for item in by_text] == [3, 2, 1]


async def test_a_condition_on_the_field_finds_the_row(database):
    await Coded(code=4).insert()
    await Coded(code=5).insert()

    found = await Coded.find_one(Coded.code == 5)

    assert found is not None
    assert found.code == 5


async def test_save_changes_writes_the_field_and_keeps_the_document_id(
    database,
):
    await StatefulCoded(code=3, name="a").insert()
    document = await StatefulCoded.find_one()
    assert document is not None
    assert document.beanie_state.is_changed is False

    document.code = 9
    assert document.beanie_state.is_changed is True
    await document.save_changes()

    assert await StatefulCoded.get_pymongo_collection().find_one() == {
        "_id": document.id,
        "id": 9,
        "name": "a",
    }
    assert document.beanie_state.is_changed is False
    again = await StatefulCoded.get(document.id)
    assert again is not None
    assert again.code == 9


async def test_save_and_replace_round_trip(database):
    document = await Coded(code=3).insert()

    document.code = 7
    await document.save()
    after_save = await Coded.get(document.id)
    document.code = 8
    await document.replace()
    after_replace = await Coded.get(document.id)

    assert after_save is not None
    assert after_replace is not None
    assert (after_save.code, after_replace.code) == (7, 8)


async def test_set_updates_the_field_and_reads_the_row_back(database):
    document = await Coded(code=3).insert()

    await document.set({Coded.code: 6})

    assert document.code == 6
    again = await Coded.get(document.id)
    assert again is not None
    assert again.code == 6


async def test_a_field_named_id_inside_an_embedded_model_is_a_plain_field(
    database,
):
    hall = await Hall(seat=Seat(id=4, label="x")).insert()

    found = await Hall.get(hall.id)

    assert found is not None
    assert found.seat == Seat(id=4, label="x")
    assert await Hall.get_pymongo_collection().find_one() == {
        "_id": hall.id,
        "seat": {"id": 4, "label": "x"},
    }


async def test_a_document_without_such_a_field_reads_its_id_as_before(
    database,
):
    inserted = await Plain(name="a").insert()

    found = await Plain.find_one()

    assert found is not None
    assert (found.id, found.name) == (inserted.id, "a")
    assert Plain(id=inserted.id).id == inserted.id


def test_a_class_without_such_a_field_reads_its_id_from_id_and_from__id():
    assert Plain.model_fields["id"].validation_alias == AliasChoices(
        "id", "_id"
    )
    assert Plain.model_fields["id"].alias == "_id"
    assert Hall.model_fields["id"].validation_alias == AliasChoices(
        "id", "_id"
    )


def test_a_row_is_read_before_init_beanie_with_the_stored_id_apart():
    stored_id = ObjectId()

    coded = NeverInitialised.model_validate({"_id": stored_id, "id": 3})

    assert (coded.id, coded.code) == (stored_id, 3)


def test_a_child_of_such_a_class_reads_the_row_the_same_way():
    stored_id = ObjectId()

    child = CodedChild.model_validate({"_id": stored_id, "id": 3, "note": "n"})

    assert (child.id, child.code, child.note) == (stored_id, 3, "n")


def test_a_field_that_only_reads_the_key_id_leaves_the_id_to_the_key__id():
    stored_id = ObjectId()

    document = ReadOnlyAlias.model_validate({"_id": stored_id, "id": 3})

    assert (document.id, document.code) == (stored_id, 3)


def test_a_field_that_reads_a_choice_of_keys_with_id_leaves_the_id_alone():
    stored_id = ObjectId()

    document = ChoiceAlias.model_validate({"_id": stored_id, "id": 3})

    assert (document.id, document.code) == (stored_id, 3)


def test_an_id_field_with_its_own_read_keys_keeps_them():
    stored_id = ObjectId()

    document = OwnReadId.model_validate({"_id": stored_id, "id": 3})

    assert (document.id, document.code) == (stored_id, 3)
    assert OwnReadId.model_fields["id"].validation_alias == AliasChoices(
        "ident", "_id"
    )


async def test_changes_and_previous_changes_name_the_field_value(database):
    document = await ChangeTracked(code=3).insert()

    document.code = 9

    assert document.beanie_state.changes() == {"id": 9}
    await document.save_changes()
    assert document.beanie_state.previous_changes() == {"id": 9}


async def test_rollback_restores_the_field_and_not_the_document_id(database):
    document = await ChangeTracked(code=3).insert()
    document_id = document.id

    document.code = 9
    document.beanie_state.rollback()

    assert (document.id, document.code) == (document_id, 3)


async def test_refresh_keeps_a_local_change_of_the_field(database):
    document = await ChangeTracked(code=3, name="a").insert()
    await ChangeTracked.get_pymongo_collection().update_one(
        {"_id": document.id}, {"$set": {"name": "b"}}
    )

    document.code = 12
    await document.refresh(merge_strategy=MergeStrategy.LOCAL)

    assert (document.code, document.name) == (12, "b")


async def test_sum_and_distinct_take_the_text_id_as_the_stored_field(database):
    await Coded(code=2).insert()
    await Coded(code=5).insert()

    assert await Coded.sum("id") == 7
    assert sorted(await Coded.distinct("id")) == [2, 5]
