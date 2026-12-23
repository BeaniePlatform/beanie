"""Introspection IR invariants and shared type-resolution rules."""

import ast
import dataclasses
from types import UnionType
from typing import Union, get_origin

import pytest

from beanie.platform.introspection import _codegen as codegen
from beanie.platform.introspection._builder import build_documents
from beanie.platform.introspection._ir import (
    IR_VERSION,
    AnyType,
    ArrayType,
    CollectionSchema,
    DatabaseSchema,
    DynamicKeys,
    EnumType,
    FieldSchema,
    Hints,
    ObjectType,
    Scalar,
    ServerInfo,
    canonical_json,
)
from beanie.platform.introspection._resolve import (
    Choice,
    Dictionary,
    Listing,
    Plain,
    Resolver,
    Shape,
)
from tests.support.introspection import collection_of, rich_schema, schema_of

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------- IR


def test_ir_version_is_a_positive_int():
    assert isinstance(IR_VERSION, int)
    assert IR_VERSION >= 1


def test_nodes_are_frozen():
    scalar = Scalar("string")
    with pytest.raises(dataclasses.FrozenInstanceError):
        scalar.bson_type = "int"


def test_structural_equality_and_hash():
    assert Scalar("string") == Scalar("string")
    assert hash(Scalar("string")) == hash(Scalar("string"))
    assert Scalar("binData", 4) != Scalar("binData", 3)
    assert rich_schema() == rich_schema()
    assert hash(rich_schema()) == hash(rich_schema())


def test_field_types_are_sorted_and_deduplicated():
    first = FieldSchema("code", (Scalar("string"), Scalar("int"), AnyType()))
    second = FieldSchema(
        "code", (AnyType(), Scalar("int"), Scalar("string"), Scalar("int"))
    )
    assert first == second
    assert len(first.types) == 3


def test_array_items_are_normalised():
    first = ArrayType((Scalar("string"), Scalar("int")))
    second = ArrayType((Scalar("int"), Scalar("string"), Scalar("int")))
    assert first == second


def test_object_fields_are_sorted_by_name():
    obj = ObjectType(
        fields=(
            FieldSchema("zeta", (Scalar("int"),)),
            FieldSchema("alpha", ()),
        )
    )
    assert [f.name for f in obj.fields] == ["alpha", "zeta"]


def test_object_rejects_duplicate_field_names():
    with pytest.raises(ValueError, match="duplicate"):
        ObjectType(
            fields=(
                FieldSchema("code", ()),
                FieldSchema("code", (Scalar("int"),)),
            )
        )


def test_object_field_lookup():
    obj = ObjectType(fields=(FieldSchema("code", (Scalar("int"),)),))
    found = obj.field("code")
    assert found is not None
    assert found.types == (Scalar("int"),)
    assert obj.field("missing") is None


@pytest.mark.parametrize("presence", [-0.1, 1.1])
def test_presence_must_be_a_fraction(presence):
    with pytest.raises(ValueError, match="presence"):
        FieldSchema("code", (), presence=presence)


def test_invalid_literals_are_rejected():
    with pytest.raises(ValueError, match="source"):
        FieldSchema("code", (), source="guess")
    with pytest.raises(ValueError, match="kind"):
        CollectionSchema(
            name="orders",
            kind="table",
            source="inferred",
            id_type=(),
            root=ObjectType(fields=()),
        )


def test_collections_are_sorted_and_names_unique():
    schema = DatabaseSchema(
        database="shop",
        generated_at="2026-01-01T00:00:00Z",
        server=ServerInfo(
            version="8.0", is_atlas=False, topology="standalone"
        ),
        collections=(collection_of("zeta"), collection_of("alpha")),
    )
    assert [c.name for c in schema.collections] == ["alpha", "zeta"]
    found = schema.collection("zeta")
    assert found is not None
    assert found.name == "zeta"
    assert schema.collection("missing") is None
    with pytest.raises(ValueError, match="duplicate"):
        DatabaseSchema(
            database="shop",
            generated_at="2026-01-01T00:00:00Z",
            server=schema.server,
            collections=(collection_of("alpha"), collection_of("alpha")),
        )


def test_indexes_are_sorted_by_name():
    schema = rich_schema()
    orders = schema.collection("orders")
    assert orders is not None
    names = [index.name for index in orders.indexes]
    assert names == sorted(names)


def test_canonical_json_is_stable():
    assert canonical_json({"b": 1, "a": [1, 2]}) == '{"a":[1,2],"b":1}'
    assert canonical_json({"a": 1, "b": 2}) == canonical_json({"b": 2, "a": 1})


# ----------------------------------------------------------------- resolve

ADDRESS = ObjectType(
    fields=(FieldSchema("city", (Scalar("string"),), required=True),)
)
STATUS = FieldSchema(
    "status",
    (EnumType(("new", "paid")),),
    required=True,
    hints=Hints(enum_values=("new", "paid")),
)


def _resolver(enums=True):
    return Resolver(enums, set())


def test_an_enum_is_a_choice_only_when_asked_for_and_not_sensitive():
    node = EnumType(("new", "paid"))
    assert isinstance(_resolver().single(node, "O", "status", False), Choice)
    assert _resolver(enums=False).single(node, "O", "status", False) == Plain(
        Scalar("string")
    )
    assert _resolver().single(node, "O", "status", True) == Plain(
        Scalar("string")
    )


def test_a_field_with_an_enum_hint_becomes_a_choice_with_a_unique_name():
    root = _resolver().root(
        collection_of("orders", STATUS, FieldSchema("kind", (Scalar("int"),))),
        "Orders",
    )
    types = {m.field.name: m.types for m in root.members}
    (choice,) = types["status"]
    assert isinstance(choice, Choice)
    assert choice.name == "OrdersStatus"
    assert choice.members == (("new", "new"), ("paid", "paid"))
    assert types["kind"] == (Plain(Scalar("int")),)


def test_equal_object_shapes_share_one_class():
    work = FieldSchema("work", (ADDRESS,))
    home = FieldSchema("home", (ADDRESS,))
    root = _resolver().root(collection_of("people", work, home), "People")
    shapes = {m.field.name: m.types[0] for m in root.members}
    assert isinstance(shapes["work"], Shape)
    assert shapes["work"] is shapes["home"]


def test_free_form_keys_are_a_dictionary_and_lists_keep_their_items():
    free = ObjectType(dynamic_keys=DynamicKeys(value_types=(Scalar("int"),)))
    root = _resolver().root(
        collection_of(
            "records",
            FieldSchema("scores", (free,)),
            FieldSchema("tags", (ArrayType((Scalar("string"),)),)),
        ),
        "Records",
    )
    kinds = {m.field.name: m.types[0] for m in root.members}
    assert kinds["scores"] == Dictionary((Plain(Scalar("int")),))
    assert kinds["tags"] == Listing((Plain(Scalar("string")),))


def test_optional_means_not_always_there_or_null():
    root = _resolver().root(
        collection_of(
            "records",
            FieldSchema("req", (Scalar("int"),), required=True),
            FieldSchema("nul", (Scalar("int"),), required=True, nullable=True),
            FieldSchema("opt", (Scalar("int"),)),
        ),
        "Records",
    )
    assert {m.field.name: m.optional for m in root.members} == {
        "req": False,
        "nul": True,
        "opt": True,
    }


def test_the_id_type_is_named_only_when_it_is_not_an_object_id():
    plain = _resolver().root(collection_of("records"), "Records")
    assert plain.id_types is None
    named = _resolver().root(
        collection_of("records", id_type=(Scalar("string"),)), "Records"
    )
    assert named.id_types == (Plain(Scalar("string")),)


@pytest.mark.parametrize("enums", [False, True])
def test_the_builder_and_the_printer_name_nested_classes_alike(enums):
    schema = schema_of(
        collection_of(
            "orders",
            STATUS,
            FieldSchema("work", (ADDRESS,)),
            FieldSchema("home", (ADDRESS,), required=True),
        )
    )
    source = codegen.generate_source(schema, enums=enums)
    written = {
        node.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ClassDef)
    }
    model = build_documents(schema, enums=enums)["orders"]
    for key, field in model.model_fields.items():
        if key not in ("status", "work", "home"):
            continue
        for part in (
            field.annotation,
            *getattr(field.annotation, "__args__", ()),
        ):
            if get_origin(part) in (Union, UnionType):
                continue
            name = getattr(part, "__name__", None)
            if name and name not in ("NoneType", "str", "int", "Any"):
                assert name in written, (name, written)


def test_the_same_shape_under_an_ordinary_and_a_sensitive_field_differs():
    inner = ObjectType(
        fields=(FieldSchema("kind", (EnumType(("a", "b")),), required=True),)
    )
    for first, second in ((False, True), (True, False)):
        walker = _resolver()
        one = walker.shape(inner, "O", "alpha", first)
        two = walker.shape(inner, "O", "zeta", second)
        by_flag = {first: one, second: two}
        assert isinstance(by_flag[False].members[0].types[0], Choice)
        assert by_flag[True].members[0].types[0] == Plain(Scalar("string"))


def test_bson_type_enum_covers_core_bson_scalar_names():
    import datetime
    from enum import StrEnum

    from bson import ObjectId

    from beanie import Document
    from beanie._codec.types import BSON_KINDS
    from beanie.platform.introspection._infer import CollectionAccumulator
    from beanie.platform.introspection._ir import BsonType
    from beanie.platform.introspection._models import from_models
    from beanie.platform.introspection._validators import from_json_schema

    assert issubclass(BsonType, StrEnum)
    enum_values = {member.value for member in BsonType}
    assert set(BSON_KINDS) <= enum_values
    assert BsonType.NULL == "null"

    acc = CollectionAccumulator()
    acc.add(
        {
            "_id": ObjectId(),
            "title": "hello",
            "count": 3,
            "big": 10**12,
            "score": 1.5,
            "active": True,
            "created": datetime.datetime(2026, 1, 1),
            "tags": ["a", None],
        }
    )
    inferred = acc.finalize(complete=True)
    for field in inferred.root.fields:
        for typ in field.types:
            if isinstance(typ, Scalar):
                assert isinstance(typ.bson_type, BsonType), (
                    field.name,
                    typ.bson_type,
                )
            elif isinstance(typ, ArrayType):
                for item in typ.items:
                    if isinstance(item, Scalar):
                        assert isinstance(item.bson_type, BsonType), item

    class TypedItem(Document):
        title: str
        quantity: int

        class Settings:
            name = "typed_items"

    model_ir = from_models([TypedItem]).collection("typed_items")
    assert model_ir is not None
    for field in model_ir.root.fields:
        for typ in field.types:
            if isinstance(typ, Scalar):
                assert isinstance(typ.bson_type, BsonType), field.name

    val_shape = from_json_schema(
        {
            "bsonType": "object",
            "properties": {
                "title": {"bsonType": "string"},
                "count": {"type": "integer"},
            },
        }
    )
    for field in val_shape.root.fields:
        for typ in field.types:
            if isinstance(typ, Scalar):
                assert isinstance(typ.bson_type, BsonType), field.name
