"""The key `id` builds the field that is stored under it (`Field(alias="id")`,
`validation_alias="id"`, a choice of keys with `id`); the id of the document is
then built from `_id`, never from `id`, in a call, a dict and a JSON text."""

import pytest
from bson import ObjectId
from pydantic import AliasChoices, AliasPath, ConfigDict, Field, TypeAdapter

from beanie import Document, View
from beanie.exceptions import ModelError
from beanie.fields import BeanieObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class Ledger(Document):
    code: int = Field(alias="id")
    title: str = ""


class LedgerEntry(Ledger):
    note: str = ""


class ReadOnlyLedger(Document):
    code: int = Field(validation_alias="id")


class ChoiceLedger(Document):
    code: int = Field(
        alias="number", validation_alias=AliasChoices("id", "number")
    )


class TwoNamesLedger(Document):
    code: int = Field(alias="id")
    owner: str = Field(default="", alias="holder")


class ChosenIdLedger(Document):
    id: BeanieObjectId | None = Field(default=None, alias="_id")
    code: int = Field(alias="id")


class NestedLedger(Document):
    code: int = Field(alias="id")
    desk: int = Field(
        default=0, validation_alias=AliasPath("office", "branch")
    )
    floor: int = Field(
        default=0,
        validation_alias=AliasChoices("level", AliasPath("building", "floor")),
    )


class ByNameLedger(Document):
    model_config = ConfigDict(validate_by_name=True, validate_by_alias=True)

    code: int = Field(alias="id")


class LedgerView(View):
    code: int = Field(alias="id")

    class Settings:
        source = Ledger
        pipeline = [{"$match": {}}]


class Receipt(Document):
    title: str = ""


def test_the_key_id_builds_the_field_in_a_call():
    assert Ledger(id=3).code == 3
    assert Ledger(id=3).id is None


def test_the_name_still_builds_the_field_in_a_call():
    assert Ledger(code=3).code == 3


def test_the_key_id_builds_the_field_in_model_validate():
    ledger = Ledger.model_validate({"id": 3, "title": "a"})

    assert (ledger.id, ledger.code, ledger.title) == (None, 3, "a")


def test_the_key_id_builds_the_field_in_model_validate_json():
    ledger = Ledger.model_validate_json('{"id": 3}')

    assert (ledger.id, ledger.code) == (None, 3)


def test_the_key_id_builds_the_field_in_a_body_validated_by_a_type_adapter():
    ledger = TypeAdapter(Ledger).validate_python({"id": 3})

    assert (ledger.id, ledger.code) == (None, 3)


def test_the_json_schema_names_the_key_id_as_an_integer():
    assert Ledger.model_json_schema()["properties"]["id"]["type"] == "integer"


def test_the_key__id_builds_the_document_id_next_to_the_key_id():
    stored_id = ObjectId()

    ledger = Ledger.model_validate({"_id": stored_id, "id": 3})

    assert (ledger.id, ledger.code) == (stored_id, 3)


def test_the_key__id_builds_the_document_id_in_a_json_text():
    stored_id = ObjectId()

    ledger = Ledger.model_validate_json(f'{{"_id": "{stored_id}", "id": 3}}')

    assert (ledger.id, ledger.code) == (stored_id, 3)


def test_a_call_with_both_the_field_name_and_the_key__id_builds_both():
    stored_id = ObjectId()

    ledger = Ledger(_id=stored_id, code=3)

    assert (ledger.id, ledger.code) == (stored_id, 3)


def test_a_child_class_builds_the_field_from_the_key_id():
    entry = LedgerEntry(id=3, note="n")

    assert (entry.id, entry.code, entry.note) == (None, 3, "n")
    assert LedgerEntry.model_validate({"id": 4}).code == 4


def test_a_validation_alias_with_the_key_id_builds_the_field_from_it():
    assert ReadOnlyLedger(id=3).code == 3
    assert ReadOnlyLedger.model_validate({"id": 3}).id is None
    assert ReadOnlyLedger(code=3).code == 3


def test_a_choice_of_keys_with_id_builds_the_field_from_the_key_id():
    assert ChoiceLedger(id=3).code == 3
    assert ChoiceLedger(number=4).code == 4
    assert ChoiceLedger(code=5).code == 5
    assert ChoiceLedger.model_validate_json('{"id": 3}').id is None


def test_every_other_aliased_field_is_still_built_by_its_name_and_its_key():
    assert TwoNamesLedger(id=1, owner="a").owner == "a"
    assert TwoNamesLedger(id=1, holder="b").owner == "b"
    assert TwoNamesLedger.model_validate({"id": 1, "owner": "c"}).owner == "c"


def test_a_document_id_declared_with_the_key__id_is_built_from_it_alone():
    stored_id = ObjectId()

    ledger = ChosenIdLedger(_id=stored_id, id=3)

    assert (ledger.id, ledger.code) == (stored_id, 3)
    assert ChosenIdLedger(id=3).id is None


def test_a_class_without_such_a_field_builds_its_id_from_id_and__id():
    stored_id = ObjectId()

    assert Receipt(id=stored_id).id == stored_id
    assert Receipt(_id=stored_id).id == stored_id
    assert Receipt.model_validate({"id": str(stored_id)}).id == stored_id
    assert Receipt.model_validate_json(f'{{"id": "{stored_id}"}}').id == (
        stored_id
    )


def test_a_field_read_from_a_path_is_read_from_the_nested_input():
    ledger = NestedLedger.model_validate(
        {"id": 3, "office": {"branch": 7}, "building": {"floor": 2}}
    )

    assert (ledger.id, ledger.code, ledger.desk, ledger.floor) == (
        None,
        3,
        7,
        2,
    )


def test_a_field_read_from_a_choice_with_a_path_keeps_each_choice():
    assert NestedLedger.model_validate({"id": 1, "level": 4}).floor == 4
    assert (
        NestedLedger.model_validate({"id": 1, "building": {"floor": 8}}).floor
        == 8
    )
    assert NestedLedger(id=1, floor=5).floor == 5
    assert NestedLedger(id=1, desk=6).desk == 6


def test_the_json_schema_lists_a_path_field_by_name_and_a_choice_by_first_text():
    properties = NestedLedger.model_json_schema()["properties"]

    assert {"id", "desk", "level"} <= set(properties)
    assert "building" not in properties
    assert "office" not in properties


def test_a_class_that_reads_by_name_with_validate_by_name_builds_the_field():
    ledger = ByNameLedger.model_validate({"id": 3})

    assert (ledger.id, ledger.code) == (None, 3)
    assert ByNameLedger(id=3).code == 3
    assert ByNameLedger(code=4).code == 4


def test_a_class_that_reads_no_alias_cannot_give_the_key_id_to_a_field():
    with pytest.raises(ModelError) as caught:

        class NoAliasLedger(Document):
            model_config = ConfigDict(
                validate_by_name=True, validate_by_alias=False
            )

            code: int = Field(alias="id")

    assert str(caught.value) == (
        "NoAliasLedger: the field 'code' is read from the key 'id', and the "
        "class reads no field by its alias (validate_by_alias=False)"
    )
    assert caught.value.beanie_hint == (
        "Remove validate_by_alias=False, or give the field another alias "
        "than 'id'."
    )


@pytest.fixture
async def database():
    async with init(Ledger, LedgerEntry, LedgerView) as database:
        yield database


async def test_a_document_built_by_the_key_id_is_inserted_and_found(database):
    inserted = await Ledger(id=3, title="a").insert()

    found = await Ledger.get(inserted.id)

    assert found is not None
    assert (found.id, found.code, found.title) == (inserted.id, 3, "a")
    assert await Ledger.get_pymongo_collection().find_one() == {
        "_id": inserted.id,
        "id": 3,
        "title": "a",
    }


async def test_a_document_built_from_a_body_is_saved_and_found(database):
    ledger = Ledger.model_validate_json('{"id": 7, "title": "b"}')

    await ledger.save()
    found = await Ledger.find_one(Ledger.code == 7)

    assert found is not None
    assert (found.id, found.code) == (ledger.id, 7)


async def test_a_row_stored_with_the_key__id_is_read_into_the_document_id(
    database,
):
    stored_id = ObjectId()
    await Ledger.get_pymongo_collection().insert_one(
        {"_id": stored_id, "id": 5, "title": "c"}
    )

    found = await Ledger.get(stored_id)

    assert found is not None
    assert (found.id, found.code) == (stored_id, 5)


async def test_a_child_class_row_is_read_with_both_keys(database):
    entry = await LedgerEntry(id=3, note="n").insert()

    found = await LedgerEntry.get(entry.id)

    assert found is not None
    assert (found.id, found.code, found.note) == (entry.id, 3, "n")


async def test_a_view_reads_the_field_from_the_key_id(database):
    await Ledger(id=3).insert()

    views = await LedgerView.find_all().to_list()

    assert [view.code for view in views] == [3]
