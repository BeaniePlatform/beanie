"""Unit tests for the compact collection schema summary returned by `describe`."""

from typing import Any

import pytest

from beanie.platform.introspection._ir import (
    AnyType,
    ArrayType,
    CollectionSchema,
    Constraints,
    DiscriminatorHint,
    DynamicKeys,
    EnumType,
    FieldSchema,
    Hints,
    IndexSpec,
    ObjectType,
    Scalar,
)
from beanie.platform.mcp._summary import (
    MAX_DEPTH,
    MAX_FIELDS,
    summarize,
    type_name,
)

pytestmark = pytest.mark.unit


def _schema(*fields: FieldSchema, **more: Any) -> CollectionSchema:
    return CollectionSchema(
        name="things",
        kind=more.pop("kind", "collection"),
        source="inferred",
        id_type=(Scalar("objectId"),),
        root=ObjectType(fields=tuple(fields)),
        **more,
    )


def _field(name: str, *types: Any, **more: Any) -> FieldSchema:
    return FieldSchema(name, types or (Scalar("string"),), **more)


def _entry(summary: dict[str, Any], path: str) -> dict[str, Any]:
    return next(f for f in summary["fields"] if f["path"] == path)


@pytest.mark.parametrize(
    "kind, name",
    [
        (Scalar("int"), "int"),
        (EnumType(("b", "a")), "enum(a|b)"),
        (ArrayType((Scalar("int"),)), "array<int>"),
        (ArrayType(()), "array<any>"),
        (ArrayType((Scalar("int"), Scalar("string"))), "array<int,string>"),
        (ObjectType(), "object"),
        (
            ObjectType(dynamic_keys=DynamicKeys(value_types=(Scalar("int"),))),
            "map<int>",
        ),
        (ObjectType(dynamic_keys=DynamicKeys()), "map<any>"),
        (AnyType(), "any"),
    ],
)
def test_type_name_formats_ir_types(kind: Any, name: str) -> None:
    assert type_name(kind) == name


def test_field_reports_type_presence_and_required_flags() -> None:
    found = summarize(
        _schema(
            _field("title", presence=0.12345, required=True),
            _field("note", nullable=True),
        )
    )
    title = _entry(found, "title")
    note = _entry(found, "note")
    assert title == {
        "path": "title",
        "types": ["string"],
        "presence": 0.123,
        "required": True,
    }
    assert note["nullable"] is True
    assert "required" not in note


def test_query_relevant_hints_and_constraints_are_listed() -> None:
    found = summarize(
        _schema(
            _field(
                "status",
                Scalar("string"),
                hints=Hints(
                    enum_values=("new", "paid"),
                    ref_collection="users",
                    format="email",
                ),
                constraints=Constraints(enum=("new", "paid", "gone")),
            )
        )
    )
    status = _entry(found, "status")
    assert status["values"] == ["new", "paid"]
    assert status["refers_to"] == "users"
    assert status["format"] == "email"
    assert status["allowed"] == ["new", "paid", "gone"]


def test_sensitive_field_is_described_and_flagged() -> None:
    inner = ObjectType(fields=(_field("deep"),))
    found = summarize(
        _schema(
            _field(
                "token",
                inner,
                hints=Hints(sensitive=True, enum_values=("x",)),
                constraints=Constraints(enum=("x",)),
            ),
            _field("open", inner),
        )
    )
    token = _entry(found, "token")
    assert token["sensitive"] is True
    assert token["values"] == ["x"]
    assert token["allowed"] == ["x"]
    assert [f["path"] for f in found["fields"]] == [
        "open",
        "open.deep",
        "token",
        "token.deep",
    ]


def test_embedded_documents_and_arrays_of_objects_are_walked() -> None:
    leaf = ObjectType(fields=(_field("postal"),))
    found = summarize(
        _schema(
            _field("address", leaf),
            _field("places", ArrayType((leaf,))),
            _field("labels", ObjectType(dynamic_keys=DynamicKeys())),
        )
    )
    paths = [f["path"] for f in found["fields"]]
    assert paths == [
        "address",
        "address.postal",
        "labels",
        "places",
        "places.postal",
    ]


def test_walk_stops_at_max_depth() -> None:
    node = ObjectType(fields=(_field("bottom"),))
    for level in range(MAX_DEPTH + 2):
        node = ObjectType(fields=(_field(f"level_{level}", node),))
    found = summarize(_schema(_field("top", node)))
    deepest = max(len(f["path"].split(".")) for f in found["fields"])
    assert deepest == MAX_DEPTH


def test_large_schema_is_truncated_with_note() -> None:
    many = [_field(f"col_{i:04d}") for i in range(MAX_FIELDS + 20)]
    found = summarize(_schema(*many))
    assert len(found["fields"]) == MAX_FIELDS
    assert f"only the first {MAX_FIELDS} fields are shown" in found["notes"]


def test_schema_with_exactly_the_limit_of_fields_has_no_truncation_note() -> (
    None
):
    exact = [_field(f"col_{i:04d}") for i in range(MAX_FIELDS)]
    found = summarize(_schema(*exact))
    assert len(found["fields"]) == MAX_FIELDS
    assert found["notes"] == []


# characterization (green before the fix): the exact note must stay when fields are dropped
def test_schema_one_field_over_the_limit_has_the_truncation_note() -> None:
    over = [_field(f"col_{i:04d}") for i in range(MAX_FIELDS + 1)]
    found = summarize(_schema(*over))
    assert len(found["fields"]) == MAX_FIELDS
    assert found["notes"] == [f"only the first {MAX_FIELDS} fields are shown"]


def test_truncation_inside_a_nested_object_has_the_note() -> None:
    inner = ObjectType(
        fields=tuple(_field(f"item_{i:04d}") for i in range(MAX_FIELDS))
    )
    found = summarize(_schema(_field("a_head"), _field("z_nested", inner)))
    assert found["notes"] == [f"only the first {MAX_FIELDS} fields are shown"]


def test_nested_walk_stops_at_max_fields_limit() -> None:
    inner = ObjectType(
        fields=tuple(_field(f"item_{i:04d}") for i in range(300))
    )
    found = summarize(_schema(_field("nested", inner), _field("tail")))
    assert len(found["fields"]) == MAX_FIELDS


def test_indexes_discriminator_and_view_metadata_are_listed() -> None:
    found = summarize(
        _schema(
            _field("code"),
            indexes=(IndexSpec("by_code", (("code", 1),), unique=True),),
            discriminator=DiscriminatorHint("kind", ("b", "a")),
            view_of="base",
            kind="view",
            notes=("careful",),
        )
    )
    assert found["kind"] == "view"
    assert found["indexes"] == [
        {"name": "by_code", "keys": ["code:1"], "unique": True}
    ]
    assert found["discriminator"] == {"field": "kind", "values": ["a", "b"]}
    assert found["view_of"] == "base"
    assert found["notes"] == ["careful"]


def test_plain_collection_omits_optional_sections() -> None:
    found = summarize(_schema(_field("code")))
    for key in ("sampled", "discriminator", "view_of"):
        assert key not in found
