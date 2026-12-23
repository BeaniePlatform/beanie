"""Contract tests pinning agreement across encoder, value reader, model reader,
builder, code generator, diff accepts table, description type names, and
BSON index options in generated source."""

import datetime
import decimal
import enum
import ipaddress
import pathlib
import re
import typing
import uuid
from decimal import Decimal

import pytest
from bson import (
    Binary,
    Code,
    DatetimeMS,
    DBRef,
    Decimal128,
    MaxKey,
    MinKey,
    ObjectId,
    Regex,
    Timestamp,
)
from bson.int64 import Int64
from pydantic import ConfigDict

from beanie import Document
from beanie._odm.utils.encoder import Encoder
from beanie.fields import PydanticObjectId
from beanie.platform.introspection import _codegen, _diff
from beanie.platform.introspection._description import describe_models
from beanie.platform.introspection._infer import scalar_type
from beanie.platform.introspection._ir import (
    CollectionSchema,
    DatabaseSchema,
    FieldSchema,
    IndexSpec,
    ObjectType,
    Scalar,
    ServerInfo,
)
from beanie.platform.introspection._models import _scalar_for
from beanie.platform.introspection._resolve import scalar_spec

pytestmark = pytest.mark.contract


def _make_field(name, *types, **kwargs):
    return FieldSchema(
        name=name,
        types=tuple(types),
        required=kwargs.pop("required", True),
        **kwargs,
    )


def _collection_schema(name, *fields, indexes=()):
    return CollectionSchema(
        name=name,
        kind="collection",
        source="inferred",
        id_type=(Scalar("objectId"),),
        root=ObjectType(fields=tuple(fields)),
        indexes=tuple(indexes),
    )


def _database_schema(*collections):
    return DatabaseSchema(
        database="shop",
        generated_at="2026-10-07T00:00:00Z",
        server=ServerInfo(version="8.0.0", is_atlas=False, topology="replset"),
        collections=tuple(collections),
    )


def _source_of(*fields):
    return _codegen.generate_source(
        _database_schema(_collection_schema("items", *fields))
    )


# ------------------------------------------- encoder / infer / models agree


class Palette(enum.Enum):
    RED = "red"


AGREE_VALUES = {
    "bool": True,
    "int": 1,
    "float": 1.5,
    "str": "s",
    "object_id": ObjectId(),
    "datetime": datetime.datetime(2020, 1, 1),
    "date": datetime.date(2020, 1, 1),
    "decimal": decimal.Decimal("1.5"),
    "decimal128": Decimal128("1.5"),
    "uuid": uuid.uuid4(),
    "bytes": b"ab",
    "bytearray": bytearray(b"ab"),
    "binary": Binary(b"ab", 5),
    "pattern": re.compile(r"a"),
    "dbref": DBRef("c", 1),
    "int64": Int64(5),
}

WRITTEN_AS_TEXT = {
    "time": datetime.time(1, 2),
    "path": pathlib.PurePath("a"),
    "ip": ipaddress.IPv4Address("1.2.3.4"),
    "enum": Palette.RED,
    "regex": Regex("a"),
}


@pytest.mark.parametrize("name", sorted(AGREE_VALUES))
def test_the_model_reader_names_what_the_encoder_writes(name):
    value = AGREE_VALUES[name]
    written = scalar_type(Encoder().encode(value))
    named = _scalar_for(type(value))
    assert named is not None
    assert named.bson_type == written.bson_type
    assert named.subtype in (None, written.subtype)


@pytest.mark.parametrize("name", sorted(WRITTEN_AS_TEXT))
def test_a_value_written_as_text_is_read_as_text(name):
    written = scalar_type(Encoder().encode(WRITTEN_AS_TEXT[name]))
    expected = "regex" if name == "regex" else "string"
    assert written.bson_type == expected


# ------------------------------------------------------ pinned type tables


MODELS_TABLE = {
    bool: ("bool", None),
    Int64: ("long", None),
    int: ("int", None),
    float: ("double", None),
    str: ("string", None),
    ObjectId: ("objectId", None),
    PydanticObjectId: ("objectId", None),
    datetime.datetime: ("date", None),
    datetime.date: ("date", None),
    Decimal: ("decimal", None),
    Decimal128: ("decimal", None),
    uuid.UUID: ("binData", 4),
    re.Pattern: ("regex", None),
    DBRef: ("dbPointer", None),
    Binary: ("binData", None),
    bytes: ("binData", 0),
    bytearray: ("binData", 0),
}


@pytest.mark.parametrize("cls", list(MODELS_TABLE), ids=lambda c: c.__name__)
def test_scalar_for_answers_as_before(cls):
    scalar = _scalar_for(cls)
    assert scalar is not None
    assert (scalar.bson_type, scalar.subtype) == MODELS_TABLE[cls]


def test_scalar_for_has_no_answer_for_a_time_or_a_timedelta():
    assert _scalar_for(datetime.time) is None
    assert _scalar_for(datetime.timedelta) is None


DECODED_VALUES = [
    (True, ("bool", None)),
    (Int64(1), ("long", None)),
    (1, ("int", None)),
    (2**31 - 1, ("int", None)),
    (2**31, ("long", None)),
    (-(2**31), ("int", None)),
    (-(2**31) - 1, ("long", None)),
    (1.5, ("double", None)),
    ("s", ("string", None)),
    (ObjectId(), ("objectId", None)),
    (datetime.datetime(2020, 1, 1), ("date", None)),
    (DatetimeMS(1), ("date", None)),
    (Decimal(1), ("decimal", None)),
    (Decimal128("1"), ("decimal", None)),
    (Binary(b"", 0), ("binData", 0)),
    (Binary(b"", 4), ("binData", 4)),
    (Binary(b"", 128), ("binData", 128)),
    (uuid.uuid4(), ("binData", 4)),
    (b"x", ("binData", 0)),
    (bytearray(b"x"), ("binData", 0)),
    (memoryview(b"x"), ("binData", 0)),
    (re.compile(r"a"), ("regex", None)),
    (Code("x"), ("javascript", None)),
    (Regex("a"), ("regex", None)),
    (Timestamp(1, 1), ("timestamp", None)),
    (MinKey(), ("minKey", None)),
    (MaxKey(), ("maxKey", None)),
    (DBRef("c", 1), ("dbPointer", None)),
]


@pytest.mark.parametrize(
    "value, expected",
    DECODED_VALUES,
    ids=[f"{type(v).__name__}-{i}" for i, (v, _) in enumerate(DECODED_VALUES)],
)
def test_scalar_type_answers_as_before(value, expected):
    scalar = scalar_type(value)
    assert (scalar.bson_type, scalar.subtype) == expected


def _annotation_label(annotation) -> str:
    if typing.get_origin(annotation) is typing.Annotated:
        return (
            f"Annotated[{_annotation_label(typing.get_args(annotation)[0])}]"
        )
    if typing.get_origin(annotation) is not None:
        members = typing.get_args(annotation)
        return " | ".join(_annotation_label(m) for m in members)
    return getattr(annotation, "__name__", str(annotation))


KINDS = [
    (("string", None), "str", "sample_field: str"),
    (("int", None), "int", "sample_field: int"),
    (("long", None), "int", "sample_field: int"),
    (("double", None), "float", "sample_field: float"),
    (("bool", None), "bool", "sample_field: bool"),
    (("objectId", None), "BeanieObjectId", "sample_field: PydanticObjectId"),
    (("date", None), "datetime", "sample_field: _datetime.datetime"),
    (
        ("decimal", None),
        "Annotated[Decimal]",
        "sample_field: DecimalAnnotation",
    ),
    (("null", None), "NoneType", "sample_field: None"),
    (("binData", None), "Annotated[Binary]", "sample_field: BsonBinary"),
    (("binData", 0), "bytes", "sample_field: bytes"),
    (
        ("binData", 4),
        "UUID | Annotated[Binary]",
        "sample_field: _uuid.UUID | BsonBinary",
    ),
    (("binData", 128), "Annotated[Binary]", "sample_field: BsonBinary"),
    (("regex", None), "Any", "sample_field: Any  # sample: regex"),
    (("timestamp", None), "Any", "sample_field: Any  # sample: timestamp"),
    (("javascript", None), "Any", "sample_field: Any  # sample: javascript"),
    (("minKey", None), "Any", "sample_field: Any  # sample: minKey"),
    (("maxKey", None), "Any", "sample_field: Any  # sample: maxKey"),
    (("dbPointer", None), "Any", "sample_field: Any  # sample: dbPointer"),
]


@pytest.mark.parametrize(
    "kind, annotation, _line", KINDS, ids=[str(k) for k, _, _ in KINDS]
)
def test_builder_annotation_answers_as_before(kind, annotation, _line):
    assert (
        _annotation_label(scalar_spec(Scalar(*kind)).runtime_type)
        == annotation
    )


@pytest.mark.parametrize(
    "kind, _annotation, line", KINDS, ids=[str(k) for k, _, _ in KINDS]
)
def test_generated_source_answers_as_before(kind, _annotation, line):
    source = _source_of(_make_field("sample_field", Scalar(*kind)))
    lines = [text.strip() for text in source.splitlines()]
    assert line in lines


ACCEPTS = {
    "string": {"string"},
    "int": {"int", "long"},
    "long": {"int", "long"},
    "double": {"double", "int", "long"},
    "bool": {"bool"},
    "objectId": {"objectId", "string"},
    "date": {"date", "string"},
    "decimal": {"decimal", "double", "int", "long", "string"},
}


def test_the_accept_table_of_the_diff_is_as_before():
    assert {k: set(v) for k, v in _diff.ACCEPTS.items()} == ACCEPTS


class ScalarCatalog(Document):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    is_active: bool
    big_count: Int64
    quantity: int
    ratio: float
    title: str
    raw_id: ObjectId
    created_at: datetime.datetime
    born_on: datetime.date
    amount: Decimal
    exact_amount: Decimal128
    token_id: uuid.UUID
    payload: Binary
    raw_bytes: bytes
    doc_id: PydanticObjectId
    alarm_at: datetime.time
    duration: datetime.timedelta


DESCRIPTION_NAMES = {
    "is_active": "bool",
    "big_count": "int64",
    "quantity": "int",
    "ratio": "float",
    "title": "str",
    "raw_id": "objectid",
    "created_at": "datetime",
    "born_on": "date",
    "amount": "decimal",
    "exact_amount": "decimal128",
    "token_id": "uuid",
    "payload": "bytes",
    "raw_bytes": "bytes",
    "doc_id": "pydanticobjectid",
    "alarm_at": "time",
    "duration": "timedelta",
}


def test_the_names_of_the_description_are_as_before():
    description = describe_models([ScalarCatalog])
    entry = description.data["models"][0]
    names = {item["name"]: item["type"]["k"] for item in entry["fields"]}
    assert names == DESCRIPTION_NAMES


GOLDEN_FIELDS = [
    ("title", ("string", None)),
    ("big_count", ("long", None)),
    ("ratio", ("double", None)),
    ("doc_id", ("objectId", None)),
    ("created_at", ("date", None)),
    ("amount", ("decimal", None)),
    ("token_id", ("binData", 4)),
    ("raw_bytes", ("binData", 0)),
    ("pattern", ("regex", None)),
]

GOLDEN = """\
import datetime as _datetime
import uuid as _uuid
from typing import Any
from beanie import Document
from beanie.fields import BsonBinary, DecimalAnnotation, PydanticObjectId
from pydantic import ConfigDict
amount: DecimalAnnotation
big_count: int
created_at: _datetime.datetime
doc_id: PydanticObjectId
pattern: Any  # sample: regex
ratio: float
raw_bytes: bytes
title: str
token_id: _uuid.UUID | BsonBinary
"""


def test_the_imports_and_fields_generated_for_many_types_are_as_before():
    fields = [_make_field(name, Scalar(*kind)) for name, kind in GOLDEN_FIELDS]
    field_prefixes = tuple(f"{name}:" for name, _ in GOLDEN_FIELDS)
    lines = [text.strip() for text in _source_of(*fields).splitlines()]
    kept = [
        text
        for text in lines
        if text.startswith(("import ", "from ", *field_prefixes))
    ]
    assert "\n".join(kept) + "\n" == GOLDEN


# -------------------------------------------- BSON options in generated code


def _load_generated_document(source: str) -> type[Document]:
    namespace: dict = {"__name__": "generated_bson_options"}
    exec(compile(source, "generated_bson_options", "exec"), namespace)
    found = [
        value
        for value in namespace.values()
        if isinstance(value, type)
        and issubclass(value, Document)
        and value is not Document
    ]
    assert len(found) == 1
    return found[0]


def test_a_date_in_a_partial_filter_is_a_datetime_in_the_class():
    index = IndexSpec(
        name="seen_1",
        keys=(("seen", 1),),
        partial_filter='{"seen":{"$gt":{"$date":"2020-01-01T00:00:00Z"}}}',
    )
    source = _codegen.generate_source(
        _database_schema(_collection_schema("things", indexes=(index,)))
    )
    model = _load_generated_document(source)
    document = model.Settings.indexes[0].document
    value = document["partialFilterExpression"]["seen"]["$gt"]
    assert isinstance(value, datetime.datetime)
    assert value.replace(tzinfo=None) == datetime.datetime(2020, 1, 1)


def test_a_plain_filter_stays_a_readable_literal():
    index = IndexSpec(
        name="count_1",
        keys=(("count", 1),),
        partial_filter='{"count":{"$gt":5}}',
    )
    source = _codegen.generate_source(
        _database_schema(_collection_schema("things", indexes=(index,)))
    )
    assert "partialFilterExpression={'$gt'" not in source
    assert 'partialFilterExpression={"count": {"$gt": 5}}' in source
    assert "json_util" not in source
