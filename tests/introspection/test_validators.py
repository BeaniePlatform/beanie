"""Unit tests for translating MongoDB `$jsonSchema` collection validators
into introspection IR (`extract_json_schema`, `from_json_schema`)."""

import pytest

from beanie.exceptions import IntrospectionError
from beanie.platform.introspection import _validators as validators
from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    ObjectType,
    Scalar,
)

pytestmark = pytest.mark.unit


def obj(properties=None, required=None, **extra):
    schema = {"bsonType": "object", "properties": properties or {}}
    if required is not None:
        schema["required"] = required
    schema.update(extra)
    return schema


def convert(properties, required=None, **extra):
    return validators.from_json_schema(obj(properties, required, **extra))


def field_of(shape, name):
    found = shape.root.field(name)
    assert found is not None, f"field {name!r} missing"
    return found


# ------------------------------------------------------------------ extraction


def test_extract_from_top_level_and_single_and_clause():
    inner = obj({"title": {"bsonType": "string"}})
    assert validators.extract_json_schema({"$jsonSchema": inner}) == inner
    validator = {
        "$and": [{"price": {"$gt": 0}}, {"$jsonSchema": inner}, "ignored"]
    }
    assert validators.extract_json_schema(validator) == inner


@pytest.mark.parametrize(
    "validator",
    [
        {},
        {"title": {"$exists": True}},
        {"$or": [{"title": 1}, {"score": 2}]},
        {"$expr": {"$gt": ["$score", 1]}},
        {
            "$and": [
                {"$jsonSchema": {"bsonType": "object"}},
                {"$jsonSchema": {"bsonType": "object"}},
            ]
        },
    ],
)
def test_extract_returns_none_when_no_single_json_schema(validator):
    assert validators.extract_json_schema(validator) is None


# ------------------------------------------------------------------ types


@pytest.mark.parametrize(
    "bson_type,expected",
    [
        ("string", {Scalar("string")}),
        ("int", {Scalar("int")}),
        ("long", {Scalar("long")}),
        ("double", {Scalar("double")}),
        ("decimal", {Scalar("decimal")}),
        ("bool", {Scalar("bool")}),
        ("date", {Scalar("date")}),
        ("objectId", {Scalar("objectId")}),
        ("binData", {Scalar("binData")}),
        ("regex", {Scalar("regex")}),
        ("timestamp", {Scalar("timestamp")}),
        (
            "number",
            {
                Scalar("int"),
                Scalar("long"),
                Scalar("double"),
                Scalar("decimal"),
            },
        ),
    ],
)
def test_bson_type_mapping(bson_type, expected):
    shape = convert({"value": {"bsonType": bson_type}})
    assert set(field_of(shape, "value").types) == expected


@pytest.mark.parametrize(
    "json_type,expected",
    [
        ("string", {Scalar("string")}),
        ("boolean", {Scalar("bool")}),
        ("integer", {Scalar("int"), Scalar("long")}),
        (
            "number",
            {
                Scalar("int"),
                Scalar("long"),
                Scalar("double"),
                Scalar("decimal"),
            },
        ),
    ],
)
def test_plain_json_schema_type_keyword(json_type, expected):
    shape = convert({"value": {"type": json_type}})
    assert set(field_of(shape, "value").types) == expected


def test_null_in_type_list_and_null_only_field():
    found = field_of(
        convert({"note": {"bsonType": ["string", "null"]}}), "note"
    )
    assert found.nullable is True
    assert found.types == (Scalar("string"),)

    null_only = field_of(convert({"note": {"bsonType": "null"}}), "note")
    assert null_only.types == (AnyType(),)
    assert null_only.nullable is True


def test_unknown_type_missing_type_and_non_schema_property():
    shape = convert({"value": {"bsonType": "mystery"}})
    assert field_of(shape, "value").types == (AnyType(),)
    assert "value: unknown type 'mystery', treated as any" in shape.notes

    assert field_of(convert({"value": {}}), "value").types == (AnyType(),)
    assert field_of(convert({"value": "not a schema"}), "value").types == (
        AnyType(),
    )


def test_every_field_has_validator_source():
    shape = convert(
        {"count": {"bsonType": "int"}, "title": {"bsonType": "string"}}
    )
    assert {f.source for f in shape.root.fields} == {"validator"}


# ------------------------------------------------------------------ required


def test_required_list_and_missing_property():
    shape = convert(
        {"title": {"bsonType": "string"}, "count": {"bsonType": "int"}},
        required=["title", "ghost"],
    )
    assert field_of(shape, "title").required is True
    assert field_of(shape, "count").required is False
    ghost = field_of(shape, "ghost")
    assert ghost.required is True
    assert ghost.types == (AnyType(),)
    assert ghost.source == "validator"


# ------------------------------------------------------------------ nested & arrays


def test_nested_objects_and_implicit_object_and_array_shapes():
    shape = convert(
        {
            "user": obj({"name": {"bsonType": "string"}}, required=["name"]),
            "implicit_obj": {"properties": {"count": {"bsonType": "int"}}},
            "implicit_arr": {"items": {"bsonType": "string"}},
        }
    )
    (user,) = field_of(shape, "user").types
    assert isinstance(user, ObjectType)
    assert user.field("name").required is True
    assert user.field("name").types == (Scalar("string"),)

    (implicit_obj,) = field_of(shape, "implicit_obj").types
    assert isinstance(implicit_obj, ObjectType)
    assert [f.name for f in implicit_obj.fields] == ["count"]

    assert field_of(shape, "implicit_arr").types == (
        ArrayType(items=(Scalar("string"),)),
    )


def test_array_items_nullable_objects_tuples_and_untyped():
    shape = convert(
        {
            "tags": {"bsonType": "array", "items": {"bsonType": "string"}},
            "bare": {"bsonType": "array"},
            "nullable_nums": {
                "bsonType": "array",
                "items": {"bsonType": ["int", "null"]},
            },
            "rows": {
                "bsonType": "array",
                "items": obj({"qty": {"bsonType": "int"}}),
            },
            "pair": {
                "bsonType": "array",
                "items": [
                    {"bsonType": "string"},
                    "skipped",
                    {"bsonType": "int"},
                ],
            },
        }
    )
    assert field_of(shape, "tags").types == (
        ArrayType(items=(Scalar("string"),)),
    )
    assert field_of(shape, "bare").types == (ArrayType(items=()),)
    assert field_of(shape, "nullable_nums").types == (
        ArrayType(items=(Scalar("int"), Scalar("null"))),
    )
    (rows_arr,) = field_of(shape, "rows").types
    assert isinstance(rows_arr, ArrayType)
    (row_obj,) = rows_arr.items
    assert isinstance(row_obj, ObjectType)
    assert row_obj.field("qty") is not None

    assert field_of(shape, "pair").types == (
        ArrayType(items=(Scalar("string"), Scalar("int"))),
    )


# ------------------------------------------------------------------ unions


@pytest.mark.parametrize("keyword", ["anyOf", "oneOf"])
def test_any_of_and_one_of_become_type_unions(keyword):
    shape = convert(
        {"value": {keyword: [{"bsonType": "string"}, {"bsonType": "int"}]}}
    )
    assert set(field_of(shape, "value").types) == {
        Scalar("string"),
        Scalar("int"),
    }


def test_alternatives_with_null_and_object_variants():
    shape = convert(
        {
            "mixed": {
                "anyOf": [
                    {"bsonType": "string"},
                    {"bsonType": "int"},
                    {"bsonType": "null"},
                    "skipped",
                ],
                "oneOf": [{"bsonType": "bool"}],
            },
            "choice": {
                "oneOf": [
                    obj({"count": {"bsonType": "int"}}),
                    obj({"label": {"bsonType": "string"}}),
                ]
            },
            "only_null": {"anyOf": [{"bsonType": "null"}]},
        }
    )
    mixed = field_of(shape, "mixed")
    assert set(mixed.types) == {
        Scalar("string"),
        Scalar("int"),
        Scalar("bool"),
    }
    assert AnyType() not in mixed.types
    assert mixed.nullable is True

    choice_types = field_of(shape, "choice").types
    assert len(choice_types) == 2
    assert all(isinstance(t, ObjectType) for t in choice_types)

    only_null = field_of(shape, "only_null")
    assert only_null.types == (AnyType(),)
    assert only_null.nullable is True


@pytest.mark.parametrize(
    "alternatives",
    [
        [{"bsonType": "string"}, {"bsonType": "null"}],
        [{"bsonType": "null"}, {"bsonType": "string"}],
    ],
)
def test_nullable_any_of_idiom_keeps_type_without_any(alternatives):
    shape = convert({"note": {"anyOf": alternatives}})
    note = field_of(shape, "note")
    assert note.types == (Scalar("string"),)
    assert note.nullable is True


# ------------------------------------------------------------------ maps


def test_additional_and_pattern_properties():
    pattern = "^[0-9a-f]{24}$"
    shape = convert(
        {
            "counts": {
                "bsonType": "object",
                "additionalProperties": {"bsonType": "int"},
            },
            "by_id": {
                "bsonType": "object",
                "patternProperties": {pattern: {"bsonType": "string"}},
            },
            "closed": obj(
                {"count": {"bsonType": "int"}}, additionalProperties=False
            ),
        }
    )
    (counts,) = field_of(shape, "counts").types
    assert isinstance(counts, ObjectType)
    assert counts.fields == ()
    assert counts.dynamic_keys is not None
    assert counts.dynamic_keys.value_types == (Scalar("int"),)
    assert counts.dynamic_keys.key_pattern is None

    (by_id,) = field_of(shape, "by_id").types
    assert isinstance(by_id, ObjectType)
    assert by_id.dynamic_keys is not None
    assert by_id.dynamic_keys.key_pattern == pattern
    assert by_id.dynamic_keys.value_types == (Scalar("string"),)

    (closed,) = field_of(shape, "closed").types
    assert isinstance(closed, ObjectType)
    assert closed.dynamic_keys is None


def test_root_pattern_and_additional_properties():
    one_pattern = validators.from_json_schema(
        {
            "bsonType": "object",
            "patternProperties": {"^x_": {"bsonType": "int"}},
        }
    )
    assert one_pattern.root.dynamic_keys.key_pattern == "^x_"
    assert one_pattern.root.dynamic_keys.value_types == (Scalar("int"),)

    merged = validators.from_json_schema(
        {
            "bsonType": "object",
            "patternProperties": {
                "^a": {"bsonType": "int"},
                "^b": {"bsonType": "string"},
            },
        }
    )
    assert merged.root.dynamic_keys.key_pattern is None
    assert merged.root.dynamic_keys.value_types == (
        Scalar("int"),
        Scalar("string"),
    )
    assert "$: several patternProperties merged into one map" in merged.notes

    add_schema = validators.from_json_schema(
        {
            "bsonType": "object",
            "additionalProperties": {"bsonType": "double"},
        }
    )
    assert add_schema.root.dynamic_keys.key_pattern is None
    assert add_schema.root.dynamic_keys.value_types == (Scalar("double"),)

    add_bool = validators.from_json_schema(
        {"bsonType": "object", "additionalProperties": False}
    )
    assert add_bool.root.dynamic_keys is None


# ------------------------------------------------------------------ constraints


def test_value_constraints_and_type_filtering():
    shape = convert(
        {
            "qty": {"bsonType": "int", "minimum": 1, "maximum": 10},
            "code": {
                "bsonType": "string",
                "minLength": 2,
                "maxLength": 5,
                "pattern": "^a",
            },
            "status": {"bsonType": "string", "enum": ["open", "closed"]},
            "filtered": {
                "bsonType": "string",
                "minimum": "low",
                "maximum": 9,
                "minLength": 1.5,
                "maxLength": 20,
                "pattern": 7,
                "enum": ["x", None, 3],
            },
            "raw_enum": {
                "bsonType": "string",
                "enum": [{"k": 1}, "x"],
            },
        }
    )
    qty = field_of(shape, "qty").constraints
    assert (qty.minimum, qty.maximum) == (1, 10)
    code = field_of(shape, "code").constraints
    assert (code.min_length, code.max_length, code.pattern) == (2, 5, "^a")
    assert field_of(shape, "status").constraints.enum == ("open", "closed")

    flt = field_of(shape, "filtered").constraints
    assert flt.minimum is None
    assert flt.maximum == 9
    assert flt.min_length is None
    assert flt.max_length == 20
    assert flt.pattern is None
    assert flt.enum == ("x", None, 3)

    raw_enum = field_of(shape, "raw_enum").constraints
    assert raw_enum.enum is None
    assert raw_enum.raw == '{"enum":[{"k":1},"x"]}'


def test_descriptive_and_unknown_root_keywords():
    shape = convert(
        {
            "title": {
                "bsonType": "string",
                "title": "Title",
                "description": "a title",
                "$comment": "note",
            }
        }
    )
    assert field_of(shape, "title").constraints.raw is None
    assert shape.notes == ()

    with_unknown = convert({}, title="Root", foo=1)
    assert "$: unsupported root keyword 'foo' ignored" in with_unknown.notes
    assert not any("title" in note for note in with_unknown.notes)


@pytest.mark.parametrize(
    "keywords",
    [
        {"minItems": 1},
        {"maxItems": 3},
        {"uniqueItems": True},
        {"allOf": [{"bsonType": "array"}]},
        {"not": {"bsonType": "null"}},
        {"multipleOf": 5},
    ],
)
def test_unsupported_keywords_are_kept_raw_and_noted(keywords):
    shape = convert({"items": {"bsonType": "array", **keywords}})
    raw = field_of(shape, "items").constraints.raw
    assert raw is not None
    for keyword in keywords:
        assert keyword in raw
        assert any(keyword in note for note in shape.notes)


# ------------------------------------------------------------------ _id & bad input


def test_id_property_split_and_default():
    custom = convert(
        {"_id": {"bsonType": "string"}, "count": {"bsonType": "int"}}
    )
    assert custom.id_type == (Scalar("string"),)
    assert custom.root.field("_id") is None
    assert [f.name for f in custom.root.fields] == ["count"]

    default = convert({"count": {"bsonType": "int"}})
    assert default.id_type == (Scalar("objectId"),)


@pytest.mark.parametrize(
    "schema,match",
    [
        ({"bsonType": "array"}, "root must be an object"),
        ({"bsonType": "string"}, "root must be an object"),
        ("not a mapping", "must be an object"),
        (["a"], "must be an object"),
        (None, "must be an object"),
    ],
)
def test_root_must_be_an_object_schema(schema, match):
    with pytest.raises(IntrospectionError, match=match) as caught:
        validators.from_json_schema(schema)
    assert caught.value.beanie_hint


def test_missing_properties_gives_empty_object():
    shape = validators.from_json_schema({"bsonType": "object"})
    assert shape.root == ObjectType(fields=())


# ------------------------------------------------------------------ root anyOf / oneOf


def _variant(kind: str, extra: str, extra_type: str = "string"):
    return {
        "bsonType": "object",
        "required": ["kind", extra],
        "properties": {
            "kind": {"bsonType": "string", "enum": [kind]},
            extra: {"bsonType": extra_type},
        },
    }


@pytest.mark.parametrize("keyword", ["anyOf", "oneOf"])
def test_root_variants_are_merged_into_one_object(keyword):
    shape = validators.from_json_schema(
        {
            "bsonType": "object",
            keyword: [_variant("a", "first"), _variant("b", "second", "int")],
        }
    )
    fields = {f.name: f for f in shape.root.fields}
    assert list(fields) == ["first", "kind", "second"]
    assert fields["kind"].required is True
    assert fields["first"].required is False
    assert fields["second"].required is False
    assert fields["first"].source == "validator"
    assert f"$: root {keyword} merged into one object" in shape.notes


def test_root_variants_unite_field_types_keep_root_fields_and_dynamic_keys():
    united = validators.from_json_schema(
        {
            "bsonType": "object",
            "anyOf": [_variant("a", "value"), _variant("b", "value", "int")],
        }
    )
    val = field_of(united, "value")
    assert val.required is True
    assert {t.bson_type for t in val.types if isinstance(t, Scalar)} == {
        "string",
        "int",
    }

    with_root = validators.from_json_schema(
        {
            "bsonType": "object",
            "required": ["code"],
            "properties": {"code": {"bsonType": "string"}},
            "anyOf": [_variant("a", "first"), _variant("b", "second")],
        }
    )
    fields = {f.name: f for f in with_root.root.fields}
    assert list(fields) == ["code", "first", "kind", "second"]
    assert fields["code"].required is True

    plain = validators.from_json_schema(_variant("a", "first"))
    assert not any("merged into one object" in n for n in plain.notes)

    dyn = validators.from_json_schema(
        {
            "bsonType": "object",
            "anyOf": [
                _variant("a", "first"),
                {
                    "bsonType": "object",
                    "patternProperties": {"^k": {"bsonType": "int"}},
                },
                {
                    "bsonType": "object",
                    "patternProperties": {"^k": {"bsonType": "string"}},
                },
            ],
        }
    )
    keys = dyn.root.dynamic_keys
    assert keys is not None
    assert {
        t.bson_type for t in keys.value_types if isinstance(t, Scalar)
    } == {"int", "string"}


def test_boolean_and_whole_float_length_constraints():
    shape = convert(
        {
            "label": {
                "bsonType": "string",
                "minLength": True,
                "maxLength": False,
            },
            "fractional": {
                "bsonType": "string",
                "minLength": 5.5,
                "maxLength": 10.25,
            },
            "mongosh_len": {
                "bsonType": "string",
                "minLength": 5.0,
                "maxLength": 10.0,
            },
        }
    )
    label_constraints = field_of(shape, "label").constraints
    assert label_constraints.min_length is None
    assert label_constraints.max_length is None
    assert label_constraints.raw is not None
    assert '"minLength":true' in label_constraints.raw
    assert '"maxLength":false' in label_constraints.raw
    assert any("label" in note and "minLength" in note for note in shape.notes)
    assert any("label" in note and "maxLength" in note for note in shape.notes)

    frac_constraints = field_of(shape, "fractional").constraints
    assert frac_constraints.min_length is None
    assert frac_constraints.max_length is None
    assert frac_constraints.raw is not None
    assert '"minLength":5.5' in frac_constraints.raw
    assert '"maxLength":10.25' in frac_constraints.raw
    assert any(
        "fractional" in note and "minLength" in note for note in shape.notes
    )
    assert any(
        "fractional" in note and "maxLength" in note for note in shape.notes
    )

    mongosh_constraints = field_of(shape, "mongosh_len").constraints
    assert mongosh_constraints.min_length == 5
    assert mongosh_constraints.max_length == 10
    assert isinstance(mongosh_constraints.min_length, int)
    assert isinstance(mongosh_constraints.max_length, int)
    assert mongosh_constraints.raw is None


def test_additional_properties_false_is_preserved_and_noted():
    field_shape = convert(
        {
            "strict_obj": {
                "bsonType": "object",
                "properties": {"name": {"bsonType": "string"}},
                "additionalProperties": False,
            }
        }
    )
    strict_raw = field_of(field_shape, "strict_obj").constraints.raw
    assert strict_raw is not None
    assert "additionalProperties" in strict_raw
    assert any(
        "strict_obj" in note and "additionalProperties" in note
        for note in field_shape.notes
    )

    root_shape = validators.from_json_schema(
        {
            "bsonType": "object",
            "properties": {"name": {"bsonType": "string"}},
            "additionalProperties": False,
        }
    )
    assert any("additionalProperties" in note for note in root_shape.notes)


def test_root_variant_unsupported_keywords_are_noted():
    shape = validators.from_json_schema(
        {
            "bsonType": "object",
            "properties": {
                "code": {"bsonType": "string", "minLength": 2},
            },
            "anyOf": [
                "not-a-mapping",
                {
                    "bsonType": "object",
                    "minProperties": 1,
                    "additionalProperties": False,
                    "properties": {
                        "name": {"bsonType": "string"},
                        "code": {
                            "bsonType": "string",
                            "maxLength": 5,
                            "format": "uuid",
                        },
                    },
                },
                {
                    "bsonType": "object",
                    "properties": {"code": {"bsonType": "int"}},
                },
            ],
        }
    )
    assert any("minProperties" in note for note in shape.notes)
    assert any("additionalProperties" in note for note in shape.notes)
    code_raw = field_of(shape, "code").constraints.raw
    assert code_raw is not None
    assert "format" in code_raw
    assert "minLength" in code_raw


def test_non_scalar_enum_is_kept_raw_and_noted():
    shape = convert(
        {
            "payload": {
                "bsonType": "string",
                "enum": [{"k": 1}, "x"],
            }
        }
    )
    constraints = field_of(shape, "payload").constraints
    assert constraints.enum is None
    assert constraints.raw == '{"enum":[{"k":1},"x"]}'
    assert any("enum" in note for note in shape.notes)


def test_constraints_inside_field_anyof_and_oneof_are_preserved_and_noted():
    shape = convert(
        {
            "code": {
                "anyOf": [
                    {
                        "bsonType": "string",
                        "minLength": 3,
                        "pattern": "^[A-Z]+$",
                    },
                    {"bsonType": "null"},
                ]
            },
            "amount": {
                "oneOf": [
                    {"bsonType": "int", "minimum": 1, "multipleOf": 5},
                    {"bsonType": "string"},
                ]
            },
        }
    )
    code_raw = field_of(shape, "code").constraints.raw
    assert code_raw is not None
    assert "minLength" in code_raw
    assert "pattern" in code_raw
    assert any("code" in note and "minLength" in note for note in shape.notes)

    amount_raw = field_of(shape, "amount").constraints.raw
    assert amount_raw is not None
    assert "minimum" in amount_raw
    assert "multipleOf" in amount_raw
    assert any(
        "amount" in note and "multipleOf" in note for note in shape.notes
    )


def test_constraints_inside_array_items_and_dynamic_keys_are_preserved_and_noted():
    shape = convert(
        {
            "tags": {
                "bsonType": "array",
                "items": {
                    "bsonType": "string",
                    "minLength": 2,
                    "format": "email",
                },
            },
            "scores": {
                "bsonType": "object",
                "patternProperties": {
                    "^s_": {"bsonType": "int", "minimum": 0}
                },
            },
            "labels": {
                "bsonType": "object",
                "additionalProperties": {
                    "bsonType": "string",
                    "maxLength": 10,
                },
            },
        }
    )
    tags_raw = field_of(shape, "tags").constraints.raw
    assert tags_raw is not None
    assert "minLength" in tags_raw
    assert "format" in tags_raw
    assert any("tags" in note and "minLength" in note for note in shape.notes)
    assert any("tags" in note and "format" in note for note in shape.notes)

    scores_raw = field_of(shape, "scores").constraints.raw
    assert scores_raw is not None
    assert "minimum" in scores_raw
    assert any("scores" in note and "minimum" in note for note in shape.notes)

    labels_raw = field_of(shape, "labels").constraints.raw
    assert labels_raw is not None
    assert "maxLength" in labels_raw
    assert any(
        "labels" in note and "maxLength" in note for note in shape.notes
    )


def test_root_variant_conflicting_constraints_are_preserved_and_noted():
    shape = validators.from_json_schema(
        {
            "bsonType": "object",
            "anyOf": [
                {
                    "bsonType": "object",
                    "properties": {
                        "code": {"bsonType": "string", "minLength": 2}
                    },
                },
                {
                    "bsonType": "object",
                    "properties": {
                        "code": {"bsonType": "string", "maxLength": 5}
                    },
                },
            ],
        }
    )
    code = field_of(shape, "code")
    assert code.constraints.raw is not None
    assert "maxLength" in code.constraints.raw
    assert any("code" in note for note in shape.notes)


def test_nested_object_unsupported_keywords_are_noted():
    shape = convert(
        {
            "entries": {
                "bsonType": "array",
                "items": {
                    "bsonType": "object",
                    "minProperties": 1,
                    "properties": {"name": {"bsonType": "string"}},
                },
            },
            "pair": {
                "bsonType": "array",
                "items": [
                    {
                        "bsonType": "string",
                        "title": "First",
                        "minLength": 2,
                    },
                    {
                        "bsonType": "object",
                        "additionalProperties": False,
                        "properties": {"id": {"bsonType": "int"}},
                    },
                ],
            },
        }
    )
    entries_raw = field_of(shape, "entries").constraints.raw
    assert entries_raw is not None
    assert "minProperties" in entries_raw
    assert any(
        "minProperties" in note and "entries" in note for note in shape.notes
    )
    pair_raw = field_of(shape, "pair").constraints.raw
    assert pair_raw is not None
    assert "minLength" in pair_raw
    assert "additionalProperties" in pair_raw
    assert "title" not in pair_raw


def test_two_level_nested_subschema_constraints_are_preserved_and_noted():
    shape = convert(
        {
            "matrix": {
                "bsonType": "array",
                "items": {
                    "bsonType": "array",
                    "items": {
                        "bsonType": "string",
                        "minLength": 3,
                        "format": "email",
                    },
                },
            },
            "mixed_list": {
                "bsonType": "array",
                "items": {
                    "anyOf": [
                        {"bsonType": "int", "minimum": 1, "multipleOf": 2},
                        {"bsonType": "null"},
                    ]
                },
            },
        }
    )
    matrix_raw = field_of(shape, "matrix").constraints.raw
    assert matrix_raw is not None
    assert "minLength" in matrix_raw
    assert "format" in matrix_raw
    assert any(
        "matrix" in note and "minLength" in note for note in shape.notes
    )
    assert any("matrix" in note and "format" in note for note in shape.notes)

    mixed_raw = field_of(shape, "mixed_list").constraints.raw
    assert mixed_raw is not None
    assert "minimum" in mixed_raw
    assert "multipleOf" in mixed_raw
    assert any(
        "mixed_list" in note and "multipleOf" in note for note in shape.notes
    )
