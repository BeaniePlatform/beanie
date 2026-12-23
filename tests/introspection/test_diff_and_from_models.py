"""Unit tests for schema diffing (`diff_schemas`) and reading Beanie document
models into introspection IR (`from_models`)."""

import dataclasses
import datetime
import enum
import json
import uuid
from decimal import Decimal
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie._odm import binding
from beanie.exceptions import IntrospectionError
from beanie.fields import BackLink, Indexed, Link, PydanticObjectId
from beanie.platform.introspection._diff import DriftReport, diff_schemas
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    CollectionSchema,
    DatabaseSchema,
    DynamicKeys,
    EnumType,
    FieldSchema,
    Hints,
    IndexSpec,
    ObjectType,
    SampleStats,
    Scalar,
    ServerInfo,
    parse_kind,
    parse_source,
)
from beanie.platform.introspection._models import from_models

pytestmark = pytest.mark.unit

OBJECT_ID_TYPE = (Scalar("objectId"),)
STR, INT, LONG, DBL, BOOL, OID = (
    Scalar("string"),
    Scalar("int"),
    Scalar("long"),
    Scalar("double"),
    Scalar("bool"),
    Scalar("objectId"),
)


def collection_of(
    name: str,
    *fields: FieldSchema,
    id_type=OBJECT_ID_TYPE,
    indexes=(),
    kind: str = "collection",
    source: str = "inferred",
) -> CollectionSchema:
    return CollectionSchema(
        name=name,
        kind=parse_kind(kind),
        source=parse_source(source),
        id_type=id_type,
        root=ObjectType(fields=tuple(fields)),
        indexes=indexes,
    )


def schema_of(*collections: CollectionSchema) -> DatabaseSchema:
    return DatabaseSchema(
        database="shop",
        generated_at="2026-10-07T12:00:00Z",
        server=ServerInfo(
            version="8.0.1", is_atlas=False, topology="standalone"
        ),
        collections=tuple(collections),
    )


def ir_field(name, *types, **kwargs):
    return FieldSchema(name, tuple(types), **kwargs)


def obj(*fields, **kwargs):
    return ObjectType(fields=tuple(fields), **kwargs)


def diff(expected, observed):
    return diff_schemas(schema_of(expected), schema_of(observed))


def one(expected_fields, observed_fields, **kwargs):
    return diff(
        collection_of("c", *expected_fields, **kwargs),
        collection_of("c", *observed_fields, **kwargs),
    )


def kinds(report):
    return [(item.kind, item.path, item.severity) for item in report.items]


def with_dynamic(name, keys):
    base = collection_of(name)
    return dataclasses.replace(
        base, root=ObjectType(fields=(), dynamic_keys=keys)
    )


def index_spec(name, *keys, **kwargs):
    return IndexSpec(name=name, keys=tuple(keys), **kwargs)


# ------------------------------------------------------------------ diff basics


def test_identical_schemas_have_no_drift():
    report = one(
        [ir_field("name", STR), ir_field("count", INT)],
        [ir_field("name", STR), ir_field("count", INT)],
    )
    assert isinstance(report, DriftReport)
    assert report.items == ()
    assert report.max_severity is None


# ------------------------------------------------------------------ diff fields


def test_field_in_data_but_not_in_expected_schema_is_warning():
    report = one(
        [ir_field("name", STR)],
        [ir_field("name", STR), ir_field("extra", INT, presence=0.4)],
    )
    assert kinds(report) == [("field_unexpected", "extra", "warning")]
    assert "40%" in report.items[0].message


def test_optional_field_never_seen_in_data_is_info():
    report = one(
        [ir_field("name", STR), ir_field("unused", INT)],
        [ir_field("name", STR)],
    )
    assert kinds(report) == [("field_missing", "unused", "info")]
    assert report.items[0].message == "never seen in the data"


def test_required_field_never_seen_in_data_is_error():
    report = one(
        [ir_field("name", STR), ir_field("must", INT, required=True)],
        [ir_field("name", STR)],
    )
    assert kinds(report) == [("field_missing", "must", "error")]
    assert (
        report.items[0].message
        == "never seen in the data, but the schema requires it"
    )


def test_required_field_missing_from_some_documents_is_error():
    report = one(
        [ir_field("name", STR, required=True)],
        [ir_field("name", STR, presence=0.8)],
    )
    assert kinds(report) == [("required_missing", "name", "error")]
    assert "80%" in report.items[0].message


def test_optional_field_missing_from_some_documents_is_fine():
    report = one(
        [ir_field("name", STR)], [ir_field("name", STR, presence=0.5)]
    )
    assert report.items == ()


# ------------------------------------------------------------------ diff types


@pytest.mark.parametrize(
    "expected,observed",
    [
        ((INT,), (INT,)),
        ((INT,), (LONG,)),
        ((LONG,), (INT,)),
        ((DBL,), (DBL, INT, LONG)),
        ((STR,), (STR,)),
        ((INT, STR), (STR,)),
        ((INT, STR), (INT, STR)),
        ((AnyType(),), (STR, INT, ObjectType(fields=()))),
        ((OID,), (OID, STR)),
        ((Scalar("date"),), (Scalar("date"), STR)),
        ((Scalar("decimal"),), (Scalar("decimal"), DBL, INT, STR)),
        ((Scalar("binData", 4),), (Scalar("binData", 4), STR)),
        ((DBL,), (DBL,)),
    ],
)
def test_compatible_types_are_not_drift(expected, observed):
    assert (
        one([ir_field("val", *expected)], [ir_field("val", *observed)]).items
        == ()
    )


@pytest.mark.parametrize(
    "expected,observed",
    [
        ((INT,), (STR,)),
        ((STR,), (INT,)),
        ((STR,), (DBL,)),
        ((INT,), (DBL,)),
        ((BOOL,), (INT,)),
        ((OID,), (INT,)),
        ((Scalar("date"),), (INT,)),
        ((INT, STR), (BOOL,)),
        ((STR,), (ObjectType(fields=()),)),
        ((INT,), (ArrayType((INT,)),)),
    ],
)
def test_incompatible_types_are_errors(expected, observed):
    report = one([ir_field("val", *expected)], [ir_field("val", *observed)])
    assert [(i.kind, i.severity) for i in report.items] == [
        ("type_mismatch", "error")
    ]


def test_type_mismatch_names_offending_types():
    report = one([ir_field("val", INT)], [ir_field("val", INT, STR)])
    assert kinds(report) == [("type_mismatch", "val", "error")]
    assert "string" in report.items[0].message

    obj_report = one([ir_field("val", STR)], [ir_field("val", obj())])
    assert "object" in obj_report.items[0].message

    arr_report = one(
        [ir_field("val", STR)], [ir_field("val", ArrayType((INT,)))]
    )
    assert "array" in arr_report.items[0].message


def test_null_where_schema_forbids_it_is_error():
    report = one([ir_field("val", STR)], [ir_field("val", STR, nullable=True)])
    assert kinds(report) == [("null_unexpected", "val", "error")]

    scalar_null = one(
        [ir_field("val", STR)], [ir_field("val", STR, Scalar("null"))]
    )
    assert kinds(scalar_null) == [("null_unexpected", "val", "error")]


def test_nullable_schema_accepts_nulls_and_any():
    assert (
        one(
            [ir_field("val", STR, nullable=True)],
            [ir_field("val", STR, nullable=True)],
        ).items
        == ()
    )
    assert (
        one(
            [ir_field("val", STR, Scalar("null"))],
            [ir_field("val", STR, Scalar("null"))],
        ).items
        == ()
    )
    assert (
        one(
            [ir_field("val", STR, nullable=True)],
            [ir_field("val", AnyType(), nullable=True)],
        ).items
        == ()
    )
    assert (
        one([ir_field("val", STR)], [ir_field("val", AnyType())]).items == ()
    )


# ------------------------------------------------------------------ diff nesting


def test_nested_objects_report_dotted_paths_and_messages():
    inner_expected = obj(
        ir_field("city", STR),
        ir_field("zip", STR, required=True),
        ir_field("code", INT, required=True),
        ir_field("note", STR),
    )
    inner_observed = obj(
        ir_field("city", STR),
        ir_field("code", STR),
        ir_field("street", STR, presence=0.3),
    )
    report = one(
        [ir_field("address", inner_expected)],
        [ir_field("address", inner_observed)],
    )
    assert sorted(kinds(report)) == sorted(
        [
            ("type_mismatch", "address.code", "error"),
            ("field_missing", "address.note", "info"),
            ("field_unexpected", "address.street", "warning"),
            ("field_missing", "address.zip", "error"),
        ]
    )
    by_path = {i.path: i.message for i in report.items}
    assert "30%" in by_path["address.street"]
    assert (
        by_path["address.zip"]
        == "never seen in the data, but the schema requires it"
    )


def test_array_elements_use_brackets_in_paths():
    expected = [ir_field("rows", ArrayType((obj(ir_field("sku", STR)),)))]
    observed = [ir_field("rows", ArrayType((obj(ir_field("sku", INT)),)))]
    assert kinds(one(expected, observed)) == [
        ("type_mismatch", "rows[].sku", "error")
    ]

    tags = one(
        [ir_field("tags", ArrayType((STR,)))],
        [ir_field("tags", ArrayType((STR, INT)))],
    )
    assert kinds(tags) == [("type_mismatch", "tags[]", "error")]


def test_nulls_inside_arrays_need_to_be_allowed():
    report = one(
        [ir_field("tags", ArrayType((STR,)))],
        [ir_field("tags", ArrayType((STR, Scalar("null"))))],
    )
    assert kinds(report) == [("null_unexpected", "tags[]", "error")]
    allowed = one(
        [ir_field("tags", ArrayType((STR, Scalar("null"))))],
        [ir_field("tags", ArrayType((STR, Scalar("null"))))],
    )
    assert allowed.items == ()


def test_unknown_array_items_match_anything():
    assert (
        one(
            [ir_field("tags", ArrayType(()))],
            [ir_field("tags", ArrayType((STR,)))],
        ).items
        == ()
    )
    assert (
        one(
            [ir_field("tags", ArrayType((STR,)))],
            [ir_field("tags", ArrayType(()))],
        ).items
        == ()
    )


def test_map_against_fixed_fields_and_root_dynamic_keys():
    expected = [ir_field("meta", obj(ir_field("count", INT)))]
    observed = [ir_field("meta", obj(dynamic_keys=DynamicKeys(None, (INT,))))]
    assert kinds(one(expected, observed)) == [
        ("shape_mismatch", "meta", "warning")
    ]

    root_report = diff(
        collection_of("c", ir_field("label", STR)),
        with_dynamic("c", DynamicKeys(None, (INT,))),
    )
    assert "shape_mismatch" in [i.kind for i in root_report.items]


def test_map_value_types_are_compared():
    expected = [ir_field("meta", obj(dynamic_keys=DynamicKeys(None, (INT,))))]
    observed = [ir_field("meta", obj(dynamic_keys=DynamicKeys(None, (STR,))))]
    assert kinds(one(expected, observed)) == [
        ("type_mismatch", "meta.*", "error")
    ]
    assert one(expected, expected).items == ()

    root_dyn = diff(
        with_dynamic("c", DynamicKeys(None, (INT,))),
        with_dynamic("c", DynamicKeys(None, (INT, STR))),
    )
    assert [(i.kind, i.path) for i in root_dyn.items] == [
        ("type_mismatch", "*")
    ]

    map_vs_fixed = diff(
        with_dynamic("c", DynamicKeys(None, (INT,))),
        collection_of("c", ir_field("left", INT), ir_field("right", STR)),
    )
    assert [(i.kind, i.path) for i in map_vs_fixed.items] == [
        ("type_mismatch", "*")
    ]


# ------------------------------------------------------------------ diff enums


def test_data_values_outside_expected_enum_hints():
    expected = [ir_field("status", STR, hints=Hints(enum_values=("a", "b")))]
    observed = [
        ir_field("status", STR, hints=Hints(enum_values=("a", "b", "c")))
    ]
    report = one(expected, observed)
    assert kinds(report) == [("enum_mismatch", "status", "error")]
    assert "c" in report.items[0].message

    assert (
        one(
            expected,
            [ir_field("status", STR, hints=Hints(enum_values=("a",)))],
        ).items
        == ()
    )
    assert one(expected, [ir_field("status", STR)]).items == ()
    assert (
        one(
            [ir_field("status", STR)],
            [ir_field("status", STR, hints=Hints(enum_values=("a",)))],
        ).items
        == ()
    )


def test_enum_type_field_diff_rules():
    kind = EnumType(("a", "b"))
    assert one([ir_field("kind", kind)], [ir_field("kind", STR)]).items == ()
    assert (
        one(
            [ir_field("kind", kind)], [ir_field("kind", EnumType(("a",)))]
        ).items
        == ()
    )

    warn = one(
        [ir_field("kind", kind)], [ir_field("kind", EnumType(("a", "z")))]
    )
    assert kinds(warn) == [("enum_value", "kind", "warning")]
    assert "z" in warn.items[0].message

    wrong = one([ir_field("kind", EnumType(("a",)))], [ir_field("kind", INT)])
    assert kinds(wrong) == [("type_mismatch", "kind", "error")]

    assert (
        one(
            [ir_field("kind", STR)], [ir_field("kind", EnumType(("a",)))]
        ).items
        == ()
    )
    wrong_obs = one(
        [ir_field("kind", INT)], [ir_field("kind", EnumType(("a",)))]
    )
    assert kinds(wrong_obs) == [("type_mismatch", "kind", "error")]


# ------------------------------------------------------------------ diff _id


def test_id_type_mismatch_and_compatibility():
    report = diff(
        collection_of("c", id_type=(STR,)),
        collection_of("c", id_type=(OID, INT)),
    )
    assert kinds(report) == [("id_type_mismatch", "_id", "error")]
    assert (
        report.items[0].message
        == "the data uses int, objectId ids, the schema expects string"
    )

    assert (
        diff(
            collection_of("c", id_type=(OID, STR)),
            collection_of("c", id_type=(STR,)),
        ).items
        == ()
    )


# ------------------------------------------------------------------ diff collections & indexes


def test_missing_unexpected_empty_and_unreadable_collections():
    report = diff_schemas(
        schema_of(collection_of("alpha"), collection_of("beta")),
        schema_of(collection_of("alpha"), collection_of("gamma")),
    )
    assert sorted(kinds(report)) == [
        ("collection_missing", "", "warning"),
        ("collection_unexpected", "", "info"),
    ]
    assert {i.kind: i.collection for i in report.items} == {
        "collection_missing": "beta",
        "collection_unexpected": "gamma",
    }

    empty_obs = dataclasses.replace(
        collection_of("alpha"),
        stats=SampleStats(
            sampled=0, estimated_total=0, strategy="head", seed=None
        ),
    )
    empty_report = diff(
        collection_of("alpha", ir_field("name", STR, required=True)),
        empty_obs,
    )
    assert kinds(empty_report) == [("collection_empty", "", "info")]

    failing = dataclasses.replace(
        collection_of("alpha"), error="not authorized"
    )
    fail_report = diff(collection_of("alpha", ir_field("name", STR)), failing)
    assert kinds(fail_report) == [("inspection_failed", "", "error")]
    assert fail_report.items[0].message == "could not read it: not authorized"


def test_index_differences_and_options():
    expected = collection_of(
        "c",
        indexes=(
            index_spec("_id_", ("_id", 1)),
            index_spec("a_1", ("a", 1)),
            index_spec("b_1", ("b", 1)),
        ),
    )
    observed = collection_of(
        "c",
        indexes=(
            index_spec("_id_", ("_id", 1)),
            index_spec("a_1", ("a", 1)),
            index_spec("c_1", ("c", 1)),
        ),
    )
    assert sorted(kinds(diff(expected, observed))) == [
        ("index_missing", "b_1", "warning"),
        ("index_unexpected", "c_1", "info"),
    ]

    opts_expected = collection_of(
        "c", indexes=(index_spec("a_1", ("a", 1), unique=True),)
    )
    opts_observed = collection_of("c", indexes=(index_spec("a_1", ("a", 1)),))
    assert kinds(diff(opts_expected, opts_observed)) == [
        ("index_changed", "a_1", "warning")
    ]

    model_no_idx = collection_of("c", source="model")
    obs_with_idx = collection_of("c", indexes=(index_spec("a_1", ("a", 1)),))
    assert kinds(diff(model_no_idx, obs_with_idx)) == [
        ("index_unexpected", "a_1", "info")
    ]

    both = (index_spec("a_1", ("a", 1)),)
    model_with_idx = collection_of("c", source="model", indexes=both)
    assert diff(model_with_idx, collection_of("c", indexes=both)).items == ()
    assert [
        i.kind for i in diff(model_with_idx, collection_of("c")).items
    ] == ["index_missing"]

    obs_id_only = collection_of("c", indexes=(index_spec("_id_", ("_id", 1)),))
    assert diff(model_no_idx, obs_id_only).items == ()


# ------------------------------------------------------------------ report output


def noisy_report():
    return one(
        [ir_field("total", INT, required=True), ir_field("gone", STR)],
        [ir_field("total", STR), ir_field("added", INT, presence=0.25)],
    )


def test_report_sorting_severity_counts_text_and_dict():
    report = noisy_report()
    keys = [(i.collection, i.path, i.kind) for i in report.items]
    assert keys == sorted(keys)
    assert noisy_report().items == report.items

    assert report.max_severity == "error"
    assert report.exceeds("error")
    assert report.exceeds("warning")
    assert report.exceeds("info")
    warn_only = one(
        [ir_field("name", STR)],
        [ir_field("name", STR), ir_field("extra", STR, presence=0.1)],
    )
    assert not warn_only.exceeds("error")
    assert warn_only.exceeds("warning")
    clean = one([ir_field("name", STR)], [ir_field("name", STR)])
    assert not clean.exceeds("info")
    assert "no differences" in clean.to_text().lower()

    counts = report.counts()
    assert sum(counts.values()) == len(report.items)
    assert counts["error"] >= 1

    text = report.to_text()
    assert "c" in text
    assert "type_mismatch" in text
    assert "total" in text
    assert "error" in text
    assert text.endswith("\n")

    data = report.to_dict()
    json.dumps(data)
    assert data["summary"]["error"] >= 1
    assert {"collection", "path", "kind", "severity", "message"} <= set(
        data["items"][0]
    )


def test_report_text_groups_by_collection_and_counts():
    expected = schema_of(
        collection_of("alpha", ir_field("title", STR, required=True)),
        collection_of("beta", ir_field("score", INT)),
    )
    observed = schema_of(
        collection_of("alpha"),
        collection_of("beta", ir_field("extra", INT)),
    )
    text = diff_schemas(expected, observed).to_text()
    assert text.splitlines()[0] == "alpha"
    assert (
        "  error   title: never seen in the data, but the schema requires it"
        "  [field_missing]"
    ) in text
    assert "\nbeta\n" in text
    assert text.rstrip().endswith("1 errors, 1 warnings, 1 info")


# ------------------------------------------------------------------ from_models


class AddressPart(BaseModel):
    city: str
    postal_code: str | None = None


class ShopMode(enum.StrEnum):
    active = "active"
    paused = "paused"


class Partner(Document):
    name: str


class Shop(Document):
    name: Annotated[str, Indexed(unique=True)]
    owner_id: PydanticObjectId
    status: ShopMode = ShopMode.active
    tier: Literal["standard", "pro"]
    price: Decimal
    ratio: float = 0.0
    created: datetime.datetime
    ident: uuid.UUID | None = None
    blob: bytes | None = None
    address: AddressPart
    tags: list[str] = Field(default_factory=list)
    meta: dict[str, int] = Field(default_factory=dict)
    anything: Any = None
    either: int | str = 0
    flag: bool = False
    ref: Link[Partner] | None = None
    back: BackLink[Partner] | None = Field(
        default=None, json_schema_extra={"original_field": "ref"}
    )
    renamed: str = Field(default="", alias="Renamed-Key")

    class Settings:
        name = "shops"


class PlainRecord(Document):
    value: int


class StringKeyRecord(Document):
    id: str = Field(alias="_id")
    value: int = 0


@pytest.fixture(scope="module")
def shop_schema():
    return from_models([Shop, PlainRecord, StringKeyRecord])


def model_field(schema, collection, name):
    found = schema.collection(collection).root.field(name)
    assert found is not None, f"{collection}.{name} missing"
    return found


def test_from_models_collection_names_source_indexes_and_ids(shop_schema):
    assert [c.name for c in shop_schema.collections] == [
        "PlainRecord",
        "StringKeyRecord",
        "shops",
    ]
    for collection in shop_schema.collections:
        assert collection.source == "model"
        assert collection.kind == "collection"
        assert collection.stats is None
    assert [i.name for i in shop_schema.collection("shops").indexes] == [
        "name_1"
    ]
    assert shop_schema.collection("shops").indexes[0].unique is True
    assert shop_schema.collection("StringKeyRecord").indexes == ()
    assert shop_schema.collection("shops").id_type == (Scalar("objectId"),)
    assert shop_schema.collection("StringKeyRecord").id_type == (
        Scalar("string"),
    )


def test_from_models_omits_document_machinery_fields(shop_schema):
    names = {f.name for f in shop_schema.collection("shops").root.fields}
    assert "id" not in names
    assert "_id" not in names
    assert "revision_id" not in names
    assert "back" not in names


@pytest.mark.parametrize(
    "name,expected",
    [
        ("name", {Scalar("string")}),
        ("owner_id", {Scalar("objectId")}),
        ("price", {Scalar("decimal")}),
        ("ratio", {Scalar("double")}),
        ("created", {Scalar("date")}),
        ("ident", {Scalar("binData", 4)}),
        ("blob", {Scalar("binData", 0)}),
        ("flag", {Scalar("bool")}),
        ("either", {Scalar("int"), Scalar("string")}),
        ("tier", {Scalar("string")}),
        ("status", {Scalar("string")}),
        ("ref", {Scalar("dbPointer")}),
    ],
)
def test_from_models_scalar_types(shop_schema, name, expected):
    assert set(model_field(shop_schema, "shops", name).types) == expected


def test_from_models_any_required_nullable_hints_nested_containers_and_alias(
    shop_schema,
):
    assert model_field(shop_schema, "shops", "anything").types == (AnyType(),)
    assert model_field(shop_schema, "shops", "name").required is True
    assert model_field(shop_schema, "shops", "price").required is True
    assert model_field(shop_schema, "shops", "ratio").required is False
    assert model_field(shop_schema, "shops", "ident").nullable is True
    assert model_field(shop_schema, "shops", "ident").required is False
    assert model_field(shop_schema, "shops", "price").nullable is False
    assert model_field(shop_schema, "shops", "tier").hints.enum_values == (
        "pro",
        "standard",
    )
    assert model_field(shop_schema, "shops", "status").hints.enum_values == (
        "active",
        "paused",
    )

    (address,) = model_field(shop_schema, "shops", "address").types
    assert isinstance(address, ObjectType)
    assert address.field("city").required is True
    assert address.field("postal_code").nullable is True
    assert address.field("postal_code").required is False

    assert model_field(shop_schema, "shops", "tags").types == (
        ArrayType(items=(Scalar("string"),)),
    )
    (meta,) = model_field(shop_schema, "shops", "meta").types
    assert isinstance(meta, ObjectType)
    assert meta.fields == ()
    assert meta.dynamic_keys is not None
    assert meta.dynamic_keys.value_types == (Scalar("int"),)

    assert (
        shop_schema.collection("shops").root.field("Renamed-Key") is not None
    )
    assert shop_schema.collection("shops").root.field("renamed") is None
    assert binding.settings_of(Shop) is None


def test_from_models_rejects_non_document_and_duplicate_collection():
    with pytest.raises(IntrospectionError, match="Document") as caught:
        from_models([AddressPart])
    assert caught.value.beanie_hint

    class DuplicateShop(Document):
        value: int

        class Settings:
            name = "shops"

    with pytest.raises(IntrospectionError, match="shops") as dup_caught:
        from_models([Shop, DuplicateShop])
    assert dup_caught.value.beanie_hint


# ------------------------------------------------------------------ from_models inheritance


class Animal(Document):
    name: str

    class Settings:
        is_root = True


class Dog(Animal):
    barks: bool = True


class Cat(Animal):
    lives: int = 9


class Puppy(Dog):
    age_weeks: int = 8


class Pet(Document):
    name: str

    class Settings:
        is_root = True
        name = "pets"
        class_key = "kind"


class Fish(Pet):
    fins: int = 2

    class Settings:
        class_value = "fish"


class EventRoot(Document):
    host: str

    class Settings:
        name = "events"
        is_root = True


class PingEvent(EventRoot):
    pass


class PongEvent(EventRoot):
    latency: int = 0


def test_from_models_family_merges_into_one_collection():
    schema = from_models([Animal, Dog, Cat, Puppy])
    assert [c.name for c in schema.collections] == ["Animal"]
    root = schema.collection("Animal").root
    assert {f.name for f in root.fields} == {
        "_class_id",
        "name",
        "barks",
        "lives",
        "age_weeks",
    }
    assert root.field("barks").hints.classes == (
        "Animal.Dog",
        "Animal.Dog.Puppy",
    )
    assert root.field("lives").hints.classes == ("Animal.Cat",)
    assert root.field("age_weeks").hints.classes == ("Animal.Dog.Puppy",)
    assert root.field("name").hints.classes is None
    assert root.field("barks").required is False
    assert root.field("name").required is True

    class_id = root.field("_class_id")
    assert class_id.types == (Scalar("string"),)
    assert class_id.hints.enum_values == (
        "Animal",
        "Animal.Cat",
        "Animal.Dog",
        "Animal.Dog.Puppy",
    )


def test_from_models_family_order_children_alone_and_custom_class_key():
    assert (
        from_models([Cat, Dog, Animal]).collections
        == from_models([Animal, Cat, Dog]).collections
    )

    child_only = from_models([Dog])
    assert [c.name for c in child_only.collections] == ["Animal"]
    assert child_only.collection("Animal").root.field("barks") is not None

    pet_root = from_models([Pet, Fish]).collection("pets").root
    assert pet_root.field("kind").hints.enum_values == ("Pet", "fish")
    assert pet_root.field("_class_id") is None
    assert pet_root.field("fins").hints.classes == ("fish",)

    events = from_models([EventRoot, PingEvent, PongEvent])
    assert [c.name for c in events.collections] == ["events"]
    ev_root = events.collection("events").root
    assert ev_root.field("latency").hints.classes == ("EventRoot.PongEvent",)
    assert ev_root.field("host").hints.classes is None
    assert ev_root.field("_class_id").hints.enum_values == (
        "EventRoot",
        "EventRoot.PingEvent",
        "EventRoot.PongEvent",
    )


def test_from_models_conflicting_child_field_types_and_duplicate_roots():
    class MixedRoot(Document):
        class Settings:
            is_root = True
            name = "mixed"

    class IntVariant(MixedRoot):
        value: int

    class StrVariant(MixedRoot):
        value: str

    value = (
        from_models([MixedRoot, IntVariant, StrVariant])
        .collection("mixed")
        .root.field("value")
    )
    assert set(value.types) == {Scalar("int"), Scalar("string")}
    assert value.hints.classes == (
        "MixedRoot.IntVariant",
        "MixedRoot.StrVariant",
    )

    class FirstRoot(Document):
        class Settings:
            is_root = True
            name = "twins"

    class SecondRoot(Document):
        class Settings:
            is_root = True
            name = "twins"

    with pytest.raises(IntrospectionError, match="twins") as caught:
        from_models([FirstRoot, SecondRoot])
    assert caught.value.beanie_hint


# ------------------------------------------------------------------ from_models links


class Owner(Document):
    name: str

    class Settings:
        name = "owners"


class Pup(Document):
    name: str
    owner: Link[Owner]
    maybe: Link[Owner] | None = None
    sitters: list[Link[Owner]] = Field(default_factory=list)
    plain: PydanticObjectId | None = None

    class Settings:
        name = "pups"


def test_from_models_links_record_target_collection():
    root = from_models([Pup, Owner]).collection("pups").root
    for name in ("owner", "maybe"):
        assert root.field(name).hints.ref_collection == "owners"
        assert root.field(name).types == (Scalar("dbPointer"),)
    assert root.field("plain").hints.ref_collection is None

    sitters = root.field("sitters")
    assert sitters.hints.ref_collection == "owners"
    (items,) = sitters.types
    assert items.items == (Scalar("dbPointer"),)

    class Kennel(Document):
        dog: Link[Dog]

    kennel_root = from_models([Kennel]).collection("Kennel").root
    assert kennel_root.field("dog").hints.ref_collection == "Animal"


def test_exceeds_rejects_unknown_severity_on_empty_and_non_empty_reports():
    for report in (DriftReport(), noisy_report()):
        with pytest.raises(IntrospectionError, match="errors") as caught:
            report.exceeds("errors")
        assert caught.value.beanie_hint
        assert "error" in caught.value.beanie_hint
        assert "warning" in caught.value.beanie_hint
        assert "info" in caught.value.beanie_hint


def test_severity_enum_is_str_compatible_and_accepted_by_exceeds():
    from beanie.platform.introspection._diff import Severity

    assert issubclass(Severity, enum.StrEnum)
    assert (Severity.ERROR, Severity.WARNING, Severity.INFO) == (
        "error",
        "warning",
        "info",
    )
    report = noisy_report()
    assert report.items
    assert all(isinstance(item.severity, Severity) for item in report.items)
    assert isinstance(report.max_severity, Severity)
    assert report.max_severity is Severity.ERROR
    assert report.exceeds(Severity.ERROR)
    assert report.exceeds(Severity.WARNING)
    assert report.exceeds(Severity.INFO)
    counts = report.counts()
    assert all(isinstance(level, Severity) for level in counts)
    assert counts[Severity.ERROR] >= 1

    warn_only = one(
        [ir_field("name", STR)],
        [ir_field("name", STR), ir_field("extra", STR, presence=0.1)],
    )
    assert isinstance(warn_only.max_severity, Severity)
    assert warn_only.max_severity is Severity.WARNING
    assert not warn_only.exceeds(Severity.ERROR)
    assert warn_only.exceeds(Severity.WARNING)
    assert warn_only.exceeds(Severity.INFO)

    empty = DriftReport()
    assert empty.max_severity is None
    assert not empty.exceeds(Severity.INFO)


# -------------------------------------------- service keys & excluded fields


def test_from_models_includes_revision_and_soft_delete_service_fields():
    class PlainNote(Document):
        title: str

        class Settings:
            name = "plain_notes"

    class VersionedNote(Document):
        title: str

        class Settings:
            name = "versioned_notes"
            use_revision = True

    class SoftNote(Document):
        title: str

        class Settings:
            name = "soft_notes"
            use_soft_delete = True

    class CustomServiceNote(Document):
        title: str

        class Settings:
            name = "custom_service_notes"
            use_revision = True
            revision_key = "rev_tag"
            use_soft_delete = True
            deleted_key = "removed_at"

    plain_schema = from_models([PlainNote])
    plain_names = {f.name for f in plain_schema.collections[0].root.fields}
    assert plain_names == {"title"}

    versioned_schema = from_models([VersionedNote])
    versioned_fields = {
        f.name: f for f in versioned_schema.collections[0].root.fields
    }
    assert "_revision_id" in versioned_fields
    assert "_deleted_at" not in versioned_fields
    rev_field = versioned_fields["_revision_id"]
    assert rev_field.types == (Scalar("binData", 4),)
    assert rev_field.required is False
    assert rev_field.nullable is True

    soft_schema = from_models([SoftNote])
    soft_fields = {f.name: f for f in soft_schema.collections[0].root.fields}
    assert "_deleted_at" in soft_fields
    assert "_revision_id" not in soft_fields
    del_field = soft_fields["_deleted_at"]
    assert del_field.types == (Scalar("date"),)
    assert del_field.required is False
    assert del_field.nullable is True

    custom_schema = from_models([CustomServiceNote])
    custom_fields = {
        f.name: f for f in custom_schema.collections[0].root.fields
    }
    assert set(custom_fields) == {"title", "rev_tag", "removed_at"}
    assert custom_fields["rev_tag"].types == (Scalar("binData", 4),)
    assert custom_fields["removed_at"].types == (Scalar("date"),)

    observed_custom = schema_of(
        collection_of(
            "custom_service_notes",
            ir_field("title", STR, presence=1.0),
            ir_field("rev_tag", Scalar("binData", 4), presence=1.0),
            ir_field(
                "removed_at", Scalar("date"), presence=1.0, nullable=True
            ),
        )
    )
    assert diff_schemas(custom_schema, observed_custom).items == ()


def test_from_models_skips_excluded_fields():
    class ScratchDetailPart(BaseModel):
        visible: int
        hidden_note: str = Field(default="", exclude=True)

    class ScratchItem(Document):
        name: str
        kept: str = Field(default="ok", exclude=False)
        conditional: str = Field(
            default="", exclude_if=lambda value: not value
        )
        scratch: str = Field(exclude=True)
        opt_scratch: str = Field(default="x", exclude=True)
        detail: ScratchDetailPart

        class Settings:
            name = "scratch_items"

    expected = from_models([ScratchItem])
    root_fields = {f.name: f for f in expected.collections[0].root.fields}
    assert set(root_fields) == {"name", "kept", "conditional", "detail"}
    detail_type = root_fields["detail"].types[0]
    assert isinstance(detail_type, ObjectType)
    assert {f.name for f in detail_type.fields} == {"visible"}

    observed = schema_of(
        collection_of(
            "scratch_items",
            ir_field("name", STR, presence=1.0),
            ir_field("kept", STR, presence=1.0),
            ir_field("conditional", STR, presence=0.5),
            ir_field("detail", obj(ir_field("visible", INT, presence=1.0))),
        )
    )
    assert diff_schemas(expected, observed).items == ()
