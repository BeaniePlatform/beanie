"""Unit tests for reading a form field by the type the model declares."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from bson import Binary, Int64, ObjectId
from bson.dbref import DBRef
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._codec.ids import uuid_binary
from beanie.exceptions import FilterError, InvalidIdError, ModelAdminError
from beanie.fields import Link
from beanie.platform.admin._browse import (
    build_filter,
    coerce,
    is_uuid_field,
    link_value,
    parse_condition,
)
from beanie.platform.admin._document_cards import reference_id
from beanie.platform.admin._editing import (
    field_text,
    fields_for_edit,
    parse_changes,
)
from beanie.platform.admin._models import (
    Declared,
    ModelAdmin,
    ModelCatalog,
    declared_fields,
    id_types,
)
from beanie.platform.introspection._ir import (
    FieldSchema,
    Hints,
    ObjectType,
    Scalar,
)
from tests.support.database import init_on

pytestmark = pytest.mark.feature

INT_ID = FieldSchema("_id", (Scalar("int"),))
OWNER = uuid.UUID("00000000-0000-0000-0000-0000000000a1")


def _form(document: dict[str, Any], **typed: str) -> dict[str, str]:
    return {**{f"f_{k}": v for k, v in typed.items()}}


def test_a_field_the_document_lacks_is_a_row_to_fill_in() -> None:
    declared = {"score": Declared("int", True)}
    [row] = fields_for_edit({"_id": 1}, declared=declared)[1:]
    assert (row.name, row.widget, row.value, row.nullable) == (
        "score",
        "text",
        "",
        True,
    )
    changes = parse_changes(
        {"_id": 1}, _form({}, score="7"), declared=declared
    )
    assert changes.set == {"score": 7}


def test_a_locked_or_hidden_field_the_document_lacks_has_no_row() -> None:
    declared = {"a": Declared("int", True), "b": Declared("int", True)}
    rows = fields_for_edit(
        {"_id": 1}, locked={"a"}, omit={"b"}, declared=declared
    )
    assert [row.name for row in rows] == ["_id"]


def test_a_missing_object_field_is_filled_in_with_json() -> None:
    declared = {"meta": Declared(None, True)}
    changes = parse_changes(
        {"_id": 1}, _form({}, meta='{"a": 1}'), declared=declared
    )
    assert changes.set == {"meta": {"a": 1}}


@pytest.mark.parametrize("text", ["", "  ", "null"])
def test_a_blank_or_null_word_does_not_clear_a_nullable_number(
    text: str,
) -> None:
    declared = {"age": Declared("int", True)}
    blank = parse_changes(
        {"_id": 1, "age": 3}, _form({}, age=text), declared=declared
    )
    assert blank.set == {}
    assert blank.errors == (
        []
        if text.strip() == ""
        else ["age: not a valid number. To clear the field, tick Set to null."]
    )


def test_the_null_control_clears_a_nullable_number() -> None:
    declared = {"age": Declared("int", True)}
    changes = parse_changes(
        {"_id": 1, "age": 3},
        {"f_age": "3", "null_age": "on"},
        declared=declared,
    )
    assert changes.set == {"age": None}


def test_the_null_control_of_a_field_that_is_null_changes_nothing() -> None:
    declared = {"age": Declared("int", True), "nick": Declared("string", True)}
    changes = parse_changes(
        {"_id": 1, "age": None, "nick": None},
        {"f_age": "", "null_age": "on", "f_nick": "", "null_nick": "on"},
        declared=declared,
    )
    assert changes.empty()
    assert changes.errors == []


def test_the_null_control_is_only_for_a_field_the_model_allows_to_be_null() -> (
    None
):
    declared = {"age": Declared("int", False)}
    changes = parse_changes(
        {"_id": 1, "age": 3},
        {"f_age": "3", "null_age": "on"},
        declared=declared,
    )
    assert changes.empty()


def test_the_word_null_stays_a_text_in_a_nullable_text_field() -> None:
    declared = {"nick": Declared("string", True)}
    changes = parse_changes(
        {"_id": 1, "nick": "a"}, _form({}, nick="null"), declared=declared
    )
    assert changes.set == {"nick": "null"}
    cleared = parse_changes(
        {"_id": 1, "nick": "a"}, _form({}, nick=""), declared=declared
    )
    assert cleared.set == {"nick": ""}


def test_a_null_text_field_with_the_control_taken_off_becomes_what_is_typed() -> (
    None
):
    declared = {"nick": Declared("string", True)}
    document = {"_id": 1, "nick": None}
    empty = parse_changes(document, {"f_nick": ""}, declared=declared)
    assert empty.set == {"nick": ""}
    typed = parse_changes(document, {"f_nick": "x"}, declared=declared)
    assert typed.set == {"nick": "x"}


def test_a_field_that_is_null_or_missing_is_a_null_row() -> None:
    declared = {
        "nick": Declared("string", True),
        "age": Declared("int", True),
        "name": Declared("string", True),
    }
    rows = {
        r.name: r
        for r in fields_for_edit(
            {"_id": 1, "nick": None, "name": "a"}, declared=declared
        )
    }
    assert rows["nick"].null is True
    assert rows["age"].null is True
    assert rows["name"].null is False


def test_a_nullable_object_or_list_field_has_the_control() -> None:
    declared = {"meta": Declared(None, True)}
    rows = fields_for_edit({"_id": 1, "meta": {"a": 1}}, declared=declared)
    assert rows[1].nullable is True
    changes = parse_changes(
        {"_id": 1, "meta": {"a": 1}},
        {"f_meta": '{"a": 1}', "null_meta": "on"},
        declared=declared,
    )
    assert changes.set == {"meta": None}


def test_a_blank_text_is_not_a_null_where_the_model_has_no_null() -> None:
    declared = {"age": Declared("int", False)}
    changes = parse_changes(
        {"_id": 1, "age": 3}, _form({}, age=""), declared=declared
    )
    assert changes.errors == ["age: not a valid number"]


def test_a_null_field_takes_the_declared_type() -> None:
    declared = {"when": Declared("date", True), "on": Declared("bool", True)}
    document = {"_id": 1, "when": None, "on": None}
    rows = {r.name: r for r in fields_for_edit(document, declared=declared)}
    assert (rows["when"].widget, rows["on"].widget) == ("datetime", "bool")
    bad = parse_changes(
        document, _form({}, when="yesterday"), declared=declared
    )
    assert bad.errors == [
        "when: not a valid date, write it as YYYY-MM-DD HH:MM:SS. "
        "To clear the field, tick Set to null."
    ]


def test_a_uuid_is_read_from_its_text_and_a_wrong_text_is_refused() -> None:
    declared = {"token": Declared("uuid", False)}
    document = {"_id": 1, "token": Binary.from_uuid(OWNER)}
    [_, row] = fields_for_edit(document, declared=declared)
    assert (row.widget, row.value) == ("text", str(OWNER))
    new = uuid.uuid4()
    changes = parse_changes(
        document, _form({}, token=str(new)), declared=declared
    )
    assert changes.set == {"token": Binary.from_uuid(new)}
    wrong = parse_changes(document, _form({}, token="nope"), declared=declared)
    assert [e.split(":")[0] for e in wrong.errors] == ["token"]


def test_a_link_keeps_its_collection_and_reads_the_id_of_the_target() -> None:
    declared = {"owner": Declared("dbPointer", False, "owners", INT_ID)}
    document = {"_id": 1, "owner": DBRef("owners", 42)}
    assert field_text(document["owner"]) == "42"
    changes = parse_changes(document, _form({}, owner="43"), declared=declared)
    assert changes.set == {"owner": DBRef("owners", 43)}
    wrong = parse_changes(document, _form({}, owner="x"), declared=declared)
    assert [e.split(":")[0] for e in wrong.errors] == ["owner"]


def test_a_link_that_is_not_set_points_at_the_declared_target() -> None:
    declared = {"owner": Declared("dbPointer", True, "owners", INT_ID)}
    changes = parse_changes(
        {"_id": 1, "owner": None}, _form({}, owner="9"), declared=declared
    )
    assert changes.set == {"owner": DBRef("owners", 9)}


def test_a_link_to_a_model_the_panel_does_not_have_is_refused_with_a_hint() -> (
    None
):
    declared = {"owner": Declared("dbPointer", False, "owners", None)}
    document = {"_id": 1, "owner": DBRef("owners", ObjectId())}
    changes = parse_changes(document, _form({}, owner="43"), declared=declared)
    assert changes.errors == [
        "owner: the model of the link target is not in the panel. "
        "Add the model of the target to the panel to change a link."
    ]


def test_a_filter_by_a_link_to_a_model_the_panel_does_not_have_is_refused() -> (
    None
):
    root = ObjectType(
        (
            FieldSchema(
                "owner",
                (Scalar("dbPointer"),),
                hints=Hints(ref_collection="owners"),
            ),
        )
    )
    condition = parse_condition("owner|is|43")
    with pytest.raises(FilterError, match="owners"):
        build_filter([condition], root)
    assert build_filter([condition], root, {"owners": INT_ID.types}) == {
        "owner.$id": 43
    }


def test_a_reference_is_the_id_of_a_link_or_the_value_itself() -> None:
    assert reference_id(DBRef("owners", 42)) == 42
    assert reference_id(42) == 42


class Wild(Document):
    name: str = ""

    class Settings:
        name = "declared_wild"
        is_root = True


class Cub(Wild):
    age: int = 1


def test_an_option_naming_no_field_of_any_class_of_the_family_is_refused() -> (
    None
):
    class Typo(ModelAdmin):
        list_display = ["age", "ages"]

    with pytest.raises(ModelAdminError, match="ages"):
        ModelCatalog.build([Wild, Cub], {Wild: Typo})


async def test_a_document_of_an_unknown_class_has_no_declared_field(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await init_on(scratch_db, Wild, Cub, skip_indexes=True)
    view = ModelCatalog.build([Wild, Cub]).views["declared_wild"]
    assert "age" in view.fields_of({"_class_id": "Wild.Cub"})
    assert view.fields_of({"_class_id": "Wild.Nobody"}) == frozenset()


def test_a_collection_without_a_model_declares_nothing() -> None:
    assert declared_fields(None, {"_id": 1}, {}) == {}


class IntOwner(Document):
    id: int

    class Settings:
        name = "declared_int_owners"


class Sample(Document):
    token: uuid.UUID
    owner: Link[IntOwner]
    age: int | None = None
    meta: dict[str, Any] | None = None
    bunch: list[int] = []

    class Settings:
        name = "declared_samples"


def test_the_model_declares_each_field_by_the_type_it_has() -> None:
    catalog = ModelCatalog.build([Sample, IntOwner])
    ids = id_types(catalog.views)
    found = declared_fields(catalog.views["declared_samples"], {}, ids)
    assert found["token"] == Declared("uuid", False)
    assert found["owner"].kind == "dbPointer"
    assert found["owner"].target == "declared_int_owners"
    assert found["owner"].target_id == FieldSchema("_id", INT_ID.types)
    assert found["age"] == Declared("int", True)
    assert found["meta"].kind is None
    assert found["bunch"].kind is None


def test_a_null_and_a_missing_field_show_their_declared_type() -> None:
    declared = {"age": Declared("int", True), "meta": Declared(None, True)}
    rows = {
        r.name: r
        for r in fields_for_edit({"_id": 1, "age": None}, declared=declared)
    }
    assert (rows["age"].type, rows["age"].nullable) == ("int", True)
    assert (rows["meta"].type, rows["meta"].nullable) == ("any", True)


def test_a_uuid_value_is_edited_without_the_model_declaring_it() -> None:
    value = Binary.from_uuid(OWNER)
    new = uuid.uuid4()
    changes = parse_changes({"_id": 1, "t": value}, _form({}, t=str(new)))
    assert changes.set == {"t": Binary.from_uuid(new)}


def test_a_binary_that_is_no_uuid_is_not_a_uuid_field() -> None:
    other = FieldSchema("x", (Scalar("binData", subtype=3),))
    assert not is_uuid_field(other)
    assert coerce("abc", other) == "abc"


def test_the_text_of_an_integer_link_is_digits_only() -> None:
    with pytest.raises(FilterError, match="not a valid integer id"):
        link_value("1_0", "owners", {"owners": INT_ID.types})


def test_a_uuid_is_the_36_character_text_only() -> None:
    assert uuid_binary(str(OWNER)) == Binary.from_uuid(OWNER)
    with pytest.raises(InvalidIdError):
        uuid_binary(OWNER.hex)


def test_a_link_edit_keeps_the_database_and_the_extra_fields_of_the_link() -> (
    None
):
    declared = {"owner": Declared("dbPointer", False, "owners", INT_ID)}
    old = DBRef("owners", 42, "other_db", note="kept")
    changes = parse_changes(
        {"_id": 1, "owner": old}, _form({}, owner="43"), declared=declared
    )
    assert changes.set == {
        "owner": DBRef("owners", 43, "other_db", note="kept")
    }


def test_a_long_stays_a_long_when_it_is_edited() -> None:
    changes = parse_changes(
        {"_id": 1, "views": Int64(5)}, _form({}, views="7")
    )
    (value,) = changes.set.values()
    assert value == 7
    assert isinstance(value, Int64)


def test_a_plain_field_row_is_not_nullable() -> None:
    rows = fields_for_edit({"_id": 1, "name": "a", "flag": True})
    assert [row.nullable for row in rows] == [False, False, False]


class Blob(Document):
    raw: bytes

    class Settings:
        name = "declared_blobs"


def test_a_binary_that_is_no_uuid_has_no_declared_type() -> None:
    catalog = ModelCatalog.build([Blob])
    found = declared_fields(catalog.views["declared_blobs"], {}, {})
    assert found["raw"].kind is None
