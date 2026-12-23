"""Class, field, and enum member naming rules, NFKC normalization, revision
field drift handling, and merge name-shadowing checks."""

import enum
import keyword

import pytest
from click.testing import CliRunner

from beanie import Document
from beanie.exceptions import GenerationError
from beanie.executors.cli import cli
from beanie.platform.introspection import _codegen as codegen
from beanie.platform.introspection._diff import diff_schemas
from beanie.platform.introspection._inspector import (
    SampleOptions,
    inspect_database,
)
from beanie.platform.introspection._models import from_models
from beanie.platform.introspection._naming import (
    FieldName,
    assign_class_names,
    assign_field_names,
    class_name,
    enum_member_names,
    reserved_field_names,
)
from beanie.platform.introspection._serialize import dumps
from tests.support.database import init_on, scratch_database
from tests.support.introspection import collection_of, schema_of

pytestmark = pytest.mark.unit


# ------------------------------------------------------------ class names


@pytest.mark.parametrize(
    "collection,expected",
    [
        ("orders", "Orders"),
        ("order_items", "OrderItems"),
        ("orderItems", "OrderItems"),
        ("user-profiles.v2", "UserProfilesV2"),
        ("HTTPLogs", "HTTPLogs"),
        ("2024_logs", "Collection2024Logs"),
        ("", "Collection"),
        ("___", "Collection"),
        ("None", "None_"),
        ("True", "True_"),
    ],
)
def test_class_name(collection, expected):
    assert class_name(collection) == expected


def test_class_name_is_always_a_valid_identifier():
    for raw in ["a b", "x$y", "9", "-", "class", "日本", "über", "a..b"]:
        name = class_name(raw)
        assert name.isidentifier()
        assert not keyword.iskeyword(name)


def test_assign_class_names_resolves_collisions_deterministically():
    names = assign_class_names(["order_items", "orderItems", "orders"])
    assert names == {
        "orderItems": "OrderItems",
        "order_items": "OrderItems2",
        "orders": "Orders",
    }


def test_assign_class_names_is_independent_of_input_order():
    first = assign_class_names(["a_b", "aB", "a-b"])
    second = assign_class_names(["a-b", "aB", "a_b"])
    assert first == second
    assert len(set(first.values())) == 3


def test_assign_class_names_avoids_reserved_names():
    names = assign_class_names(
        ["document", "basemodel"], reserved=["Document"]
    )
    assert names["document"] == "Document2"
    assert names["basemodel"] == "Basemodel"


# ------------------------------------------------------------ field names


@pytest.mark.parametrize(
    "key,expected_name,expected_alias",
    [
        ("name", "name", None),
        ("customerId", "customerId", None),
        ("class", "class_", "class"),
        ("None", "None_", "None"),
        ("first-name", "first_name", "first-name"),
        ("first name", "first_name", "first name"),
        ("a.b", "a_b", "a.b"),
        ("$set", "set_", "$set"),
        ("2fa", "f_2fa", "2fa"),
        ("_internal", "internal", "_internal"),
        ("__v", "v", "__v"),
        ("id", "id_", "id"),
        ("beanie_revision_id", "beanie_revision_id_", "beanie_revision_id"),
        ("model_config", "f_model_config", "model_config"),
        ("save", "save_", "save"),
        ("", "field", ""),
        ("___", "field", "___"),
        ("имя", "имя", None),
    ],
)
def test_field_name_mapping(key, expected_name, expected_alias):
    mapped = assign_field_names([key])[key]
    assert mapped == FieldName(expected_name, expected_alias)


def test_field_names_are_always_valid_and_not_reserved():
    reserved = reserved_field_names()
    keys = ["a b", "x$y", "9", "-", "class", "_", "__", "def", "model_x", "id"]
    for key, mapped in assign_field_names(keys).items():
        assert mapped.name.isidentifier(), key
        assert not keyword.iskeyword(mapped.name), key
        assert mapped.name not in reserved, key
        assert not mapped.name.startswith("_"), key
        assert (mapped.alias is None) == (mapped.name == key), key


def test_assign_field_names_resolves_collisions_deterministically():
    keys = ["a-b", "a_b", "a.b"]
    first = assign_field_names(keys)
    second = assign_field_names(list(reversed(keys)))
    assert first == second
    assert len({mapped.name for mapped in first.values()}) == 3
    assert first["a_b"] == FieldName("a_b", None)


def test_snake_case_option():
    mapped = assign_field_names(
        ["customerId", "HTTPCode", "already_snake"], snake_case=True
    )
    assert mapped["customerId"] == FieldName("customer_id", "customerId")
    assert mapped["HTTPCode"] == FieldName("http_code", "HTTPCode")
    assert mapped["already_snake"] == FieldName("already_snake", None)


def test_extra_reserved_names():
    mapped = assign_field_names(["total"], reserved=["total"])
    assert mapped["total"] == FieldName("total_", "total")


def test_reserved_field_names_cover_python_and_document_attributes():
    reserved = reserved_field_names()
    assert "class" in reserved
    assert {"id", "beanie_revision_id", "save", "model_dump"} <= reserved


# ------------------------------------------------------- enum member names


def test_enum_member_names_are_valid_and_unique():
    mapped = enum_member_names(
        ["new", "paid-in-full", "2fa", "None", "_x", "a b", "a_b", ""]
    )
    assert mapped["new"] == "new"
    assert mapped["paid-in-full"] == "paid_in_full"
    assert mapped["2fa"] == "v_2fa"
    assert mapped["None"] == "None_"
    assert mapped["_x"] == "v_x"
    names = list(mapped.values())
    assert len(set(names)) == len(names)
    assert all(
        name.isidentifier() and not keyword.iskeyword(name) for name in names
    )


def test_enum_member_names_do_not_depend_on_order():
    first = enum_member_names(["a b", "a_b", "a-b"])
    second = enum_member_names(["a-b", "a_b", "a b"])
    assert first == second


ODD_KEYS = ["x²", "a½", "n¹", "café", "данные"]


def test_field_names_are_always_valid_identifiers():
    mapped = assign_field_names(ODD_KEYS)
    for key, field in mapped.items():
        assert field.name.isidentifier(), key
    assert mapped["x²"].alias == "x²"
    assert mapped["café"].name == "café"


def test_enum_member_names_are_always_valid_identifiers():
    mapped = enum_member_names(ODD_KEYS)
    assert all(name.isidentifier() for name in mapped.values())
    assert len(set(mapped.values())) == len(ODD_KEYS)


def test_class_names_are_always_valid_identifiers():
    for collection in ["x²", "a½b", "²", "orders²"]:
        assert class_name(collection).isidentifier(), collection


# ----------------------------------- enum attributes, NFKC, and use_revision

LIGATURE = "ﬁ"


@pytest.mark.parametrize("value", ["mro", "name", "value", "title", "upper"])
def test_an_enum_value_that_names_an_enum_attribute_gets_a_suffix(value):
    assert enum_member_names([value])[value] == value + "_"


@pytest.mark.parametrize("value", ["mro", "name", "value"])
def test_such_a_member_name_makes_a_real_enum(value):
    members = enum_member_names([value, "other"])
    made = enum.Enum("Status", {name: v for v, name in members.items()})
    assert made(value).value == value


def test_an_ordinary_value_keeps_its_name():
    assert enum_member_names(["paid", "open"]) == {
        "paid": "paid",
        "open": "open",
    }


def test_keys_equal_after_nfkc_get_two_names_and_an_alias():
    names = assign_field_names([LIGATURE + "eld", "field"])
    assert names["field"].name == "field"
    assert names["field"].alias is None
    other = names[LIGATURE + "eld"]
    assert other.name != "field"
    assert other.name.isidentifier()
    assert other.alias == LIGATURE + "eld"


def test_a_key_with_a_ligature_alone_is_named_in_nfkc_with_an_alias():
    names = assign_field_names([LIGATURE + "eld"])
    assert names[LIGATURE + "eld"].name == "field"
    assert names[LIGATURE + "eld"].alias == LIGATURE + "eld"


def test_class_names_and_members_are_in_nfkc():
    assert class_name(LIGATURE + "x") == "Fix"
    members = enum_member_names([LIGATURE + "x", "fix"])
    assert len(set(members.values())) == 2
    assert all(name.isascii() for name in members.values())


class RevisionedNote(Document):
    sequence: int

    class Settings:
        use_revision = True


async def test_a_model_with_use_revision_has_no_drift_after_inserts():
    async with scratch_database("naming_rev") as database:
        await init_on(database, RevisionedNote, skip_indexes=True)
        for index in range(3):
            await RevisionedNote(sequence=index).insert()
        observed = await inspect_database(
            database, options=SampleOptions(strategy="full")
        )
        report = diff_schemas(from_models([RevisionedNote]), observed)
        assert [
            item for item in report.items if item.path == "revision_id"
        ] == []


# ----------------------------------------- merge never shadows module names

MERGE_SCHEMA = schema_of(collection_of("things"))


def test_a_variable_of_the_module_is_not_shadowed():
    with pytest.raises(GenerationError) as error:
        codegen.merge_into_module("Things = 5\n", MERGE_SCHEMA)
    assert "Things" in str(error.value)
    assert "collections=[...]" in error.value.beanie_hint


@pytest.mark.parametrize(
    "source",
    [
        "def Things():\n    return 1\n",
        "from somewhere import Things\n",
        "import Things\n",
        "Things: int = 1\n",
    ],
)
def test_a_function_an_import_or_an_annotated_name_is_not_shadowed(source):
    with pytest.raises(GenerationError) as error:
        codegen.merge_into_module(source, MERGE_SCHEMA)
    assert "Things" in str(error.value)
    assert "collections=[...]" in error.value.beanie_hint


def test_a_class_of_the_same_name_is_still_skipped():
    result = codegen.merge_into_module(
        "class Things:\n    pass\n", MERGE_SCHEMA
    )
    assert result.skipped == ("Things",)
    assert result.added == ()


@pytest.mark.parametrize(
    "source",
    [
        "a, Things = 1, 2\n",
        "for Things in range(2):\n    pass\n",
        "with open('x') as Things:\n    pass\n",
        "try:\n    import Things\nexcept ImportError:\n    Things = None\n",
        "if True:\n    Things = 1\n",
    ],
)
def test_a_name_bound_in_a_block_or_a_tuple_is_not_shadowed(source):
    with pytest.raises(GenerationError) as error:
        codegen.merge_into_module(source, MERGE_SCHEMA)
    assert "Things" in str(error.value)
    assert "collections=[...]" in error.value.beanie_hint


def test_a_name_inside_a_function_is_not_a_clash():
    result = codegen.merge_into_module(
        "def make():\n    Things = 1\n    return Things\n", MERGE_SCHEMA
    )
    assert result.added == ("Things",)


def test_the_command_says_it_without_a_traceback(tmp_path):
    schema = tmp_path / "schema.json"
    schema.write_text(dumps(MERGE_SCHEMA), encoding="utf8")
    models = tmp_path / "models.py"
    models.write_text("Things = 5\n", encoding="utf8")
    result = CliRunner().invoke(
        cli,
        [
            "generate",
            "models",
            "--all",
            "--schema",
            str(schema),
            "--out",
            str(models),
        ],
    )
    assert result.exit_code != 0
    assert "Things" in result.output
    assert isinstance(result.exception, SystemExit)
    assert models.read_text(encoding="utf8") == "Things = 5\n"


def test_a_match_capture_is_not_shadowed():
    source = "match 1:\n    case Things:\n        pass\n"
    with pytest.raises(GenerationError) as error:
        codegen.merge_into_module(source, MERGE_SCHEMA)
    assert "Things" in str(error.value)
    assert "collections=[...]" in error.value.beanie_hint
