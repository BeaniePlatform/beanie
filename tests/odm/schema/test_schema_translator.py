"""Unit tests for the Pydantic-to-$jsonSchema collection validator translator,
plain stored types, and the field-shape type matrix."""

import collections
import datetime as dt
import decimal
import enum
import ipaddress
import pathlib
import uuid
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal, NamedTuple, NewType

import pytest
from pydantic import AnyUrl, BaseModel, Field, HttpUrl, RootModel, SecretStr
from pymongo.errors import WriteError

from beanie import Document
from beanie._odm.utils.init.schema import collection_validator
from beanie.fields import BackLink, Link, PydanticObjectId, Sensitive
from tests.support.database import init

pytestmark = pytest.mark.unit

AccountCode = NewType("AccountCode", int)


class Color(enum.Enum):
    RED = "red"
    BLUE = "blue"


class LabelColor(enum.StrEnum):
    RED = "red"
    BLUE = "blue"


class PriorityLevel(enum.IntEnum):
    LOW = 1
    HIGH = 2


class AddressPart(BaseModel):
    city: str
    postal_code: str | None = None


class TargetItem(Document):
    title: str


class CatalogEntry(Document):
    title: str
    quantity: int = 0
    rating: float = 0.0
    active: bool = True
    created_at: dt.datetime | None = None
    release_day: dt.date | None = None
    price: decimal.Decimal | None = None
    token: uuid.UUID | None = None
    payload: bytes | None = None
    owner_id: PydanticObjectId | None = None
    tags: list[str] = []
    address: AddressPart | None = None
    color: Color = Color.RED
    category: Literal["alpha", "beta"] = "alpha"
    metadata: dict[str, Any] = {}
    anything: Any = None


class DetailPart(BaseModel):
    count: int
    label: str = "default"


class CatPart(BaseModel):
    kind: Literal["cat"]
    lives: int


class DogPart(BaseModel):
    kind: Literal["dog"]
    barks: bool


class Coordinates(NamedTuple):
    latitude: int
    label: str


class TreeNodePart(BaseModel):
    value: int
    child: "TreeNodePart | None" = None


TreeNodePart.model_rebuild()


def _validator_body(*classes: type[Document]) -> dict[str, Any]:
    validator = collection_validator(list(classes))
    assert validator is not None
    assert list(validator) == ["$jsonSchema"]
    return validator["$jsonSchema"]


def _property_schema(*classes: type[Document], name: str) -> dict[str, Any]:
    return _validator_body(*classes)["properties"][name]


def test_validator_is_object_schema_with_required_fields() -> None:
    schema = _validator_body(CatalogEntry)
    assert schema["bsonType"] == "object"
    assert schema["required"] == ["title"]
    assert "_id" not in schema.get("required", [])


def test_plain_scalar_types_become_bson_types() -> None:
    assert _property_schema(CatalogEntry, name="title") == {
        "bsonType": "string"
    }
    assert _property_schema(CatalogEntry, name="quantity") == {
        "bsonType": ["int", "long"]
    }
    assert _property_schema(CatalogEntry, name="rating") == {
        "bsonType": ["double", "int", "long"]
    }
    assert _property_schema(CatalogEntry, name="active") == {
        "bsonType": "bool"
    }


def test_stored_forms_of_dates_decimals_uuids_bytes_and_object_ids() -> None:
    assert _property_schema(CatalogEntry, name="release_day")["anyOf"][0] == {
        "bsonType": "date"
    }
    assert _property_schema(CatalogEntry, name="created_at")["anyOf"][0] == {
        "bsonType": "date"
    }
    assert _property_schema(CatalogEntry, name="price")["anyOf"][0] == {
        "bsonType": "decimal"
    }
    assert _property_schema(CatalogEntry, name="token")["anyOf"][0] == {
        "bsonType": "binData"
    }
    assert _property_schema(CatalogEntry, name="payload")["anyOf"][0] == {
        "bsonType": "binData"
    }
    assert _property_schema(CatalogEntry, name="owner_id")["anyOf"][0] == {
        "bsonType": "objectId"
    }


def test_optional_field_also_accepts_null() -> None:
    assert _property_schema(CatalogEntry, name="created_at") == {
        "anyOf": [{"bsonType": "date"}, {"bsonType": "null"}]
    }


def test_lists_enums_literals_dicts_any_and_nested_models() -> None:
    assert _property_schema(CatalogEntry, name="tags") == {
        "bsonType": "array",
        "items": {"bsonType": "string"},
    }
    assert _property_schema(CatalogEntry, name="color") == {
        "enum": ["red", "blue"]
    }
    assert _property_schema(CatalogEntry, name="category") == {
        "enum": ["alpha", "beta"]
    }
    assert _property_schema(CatalogEntry, name="metadata") == {
        "bsonType": "object"
    }
    assert _property_schema(CatalogEntry, name="anything") == {}
    address = _property_schema(CatalogEntry, name="address")["anyOf"][0]
    assert address["bsonType"] == "object"
    assert address["required"] == ["city"]
    assert address["properties"]["postal_code"]["anyOf"][1] == {
        "bsonType": "null"
    }


def test_stored_name_uses_field_alias() -> None:
    class AliasedProfile(Document):
        user_name: str = Field(alias="userName")

    schema = _validator_body(AliasedProfile)
    assert "userName" in schema["properties"]
    assert "user_name" not in schema["properties"]
    assert schema["required"] == ["userName"]


def test_id_and_revision_fields_use_service_keys() -> None:
    class TrackedNote(Document):
        title: str

        class Settings:
            use_revision = True
            use_soft_delete = True

    schema = _validator_body(TrackedNote)
    assert "id" not in schema["properties"]
    assert "revision_id" not in schema["properties"]
    assert schema["properties"]["_revision_id"] == {"bsonType": "binData"}
    assert schema["properties"]["_deleted_at"] == {
        "anyOf": [{"bsonType": "date"}, {"bsonType": "null"}]
    }


def test_service_keys_follow_custom_settings_names() -> None:
    class CustomTrackedNote(Document):
        title: str

        class Settings:
            use_revision = True
            revision_key = "rev"
            use_soft_delete = True
            deleted_key = "gone"

    properties = _validator_body(CustomTrackedNote)["properties"]
    assert "rev" in properties
    assert "gone" in properties
    assert "_revision_id" not in properties
    assert "_deleted_at" not in properties


def test_link_is_stored_as_reference_object() -> None:
    class ReferenceHolder(Document):
        primary: Link[TargetItem]
        related: list[Link[TargetItem]] = []

    properties = _validator_body(ReferenceHolder)["properties"]
    assert properties["primary"] == {"bsonType": "object"}
    assert properties["related"] == {
        "bsonType": "array",
        "items": {"bsonType": "object"},
    }


def test_annotated_field_is_unwrapped() -> None:
    class CodedItem(Document):
        code: Annotated[str, Field(min_length=2)]

    assert _property_schema(CodedItem, name="code") == {"bsonType": "string"}


def test_untranslatable_type_gives_no_validator() -> None:
    class PairDocument(Document):
        pair: tuple[int, str]

    assert collection_validator([PairDocument]) is None


def test_classes_of_one_collection_are_joined_with_any_of() -> None:
    class Vehicle(Document):
        model_name: str

        class Settings:
            is_root = True

    class Truck(Vehicle):
        payload_tons: int = 0

    schema = _validator_body(Vehicle, Truck)
    assert len(schema["anyOf"]) == 2
    assert schema["anyOf"][0]["required"] == ["model_name"]
    assert "payload_tons" in schema["anyOf"][1]["properties"]


def test_untranslatable_child_leaves_family_without_validator() -> None:
    class BaseRecord(Document):
        title: str

        class Settings:
            is_root = True

    class PairRecord(BaseRecord):
        pair: tuple[int, str] = (1, "a")

    assert collection_validator([BaseRecord, PairRecord]) is None


def test_root_model_is_described_by_its_root_value() -> None:
    class TagList(RootModel[list[str]]):
        pass

    class TaggedItem(Document):
        tags: TagList

    assert _property_schema(TaggedItem, name="tags") == {
        "bsonType": "array",
        "items": {"bsonType": "string"},
    }


def test_keep_nulls_false_makes_nullable_field_not_required() -> None:
    class CompactRecord(Document):
        text: str
        maybe_count: int | None
        anything: Any

        class Settings:
            keep_nulls = False

    assert _validator_body(CompactRecord)["required"] == ["text"]


def test_recursive_model_gives_no_validator_and_no_error() -> None:
    class TreeDocument(Document):
        root: TreeNodePart

    assert collection_validator([TreeDocument]) is None


def test_subclass_of_plain_type_reads_as_plain_type() -> None:
    class EmailAddress(str):
        @classmethod
        def __get_pydantic_core_schema__(
            cls, source: Any, handler: Any
        ) -> Any:
            return handler(str)

    class ContactCard(Document):
        email: EmailAddress

    assert _property_schema(ContactCard, name="email") == {
        "bsonType": "string"
    }


def test_id_is_not_required_even_without_default() -> None:
    class NumberedItem(Document):
        id: int
        text: str

    assert _validator_body(NumberedItem)["required"] == ["text"]


def test_keep_nulls_false_reaches_embedded_models() -> None:
    class InnerPart(BaseModel):
        maybe_count: int | None
        number: int = 1

    class OuterRecord(Document):
        inner: InnerPart
        many: list[InnerPart] = []

        class Settings:
            keep_nulls = False

    properties = _validator_body(OuterRecord)["properties"]
    assert "required" not in properties["inner"]
    assert "required" not in properties["many"]["items"]


def test_literal_with_none_takes_null_under_keep_nulls_false() -> None:
    class MarkedRecord(Document):
        mark: Literal["x", None]

        class Settings:
            keep_nulls = False

    assert "required" not in _validator_body(MarkedRecord)


def test_empty_class_list_returns_no_validator() -> None:
    assert collection_validator([]) is None


def test_excluded_and_backlink_fields_are_omitted_from_validator() -> None:
    class AuthorProfile(Document):
        name: str
        ephemeral: str = Field(exclude=True)
        primary_item: BackLink[TargetItem] = Field(
            json_schema_extra={"original_field": "author"}
        )

    schema = _validator_body(AuthorProfile)
    assert "name" in schema["properties"]
    assert "ephemeral" not in schema["properties"]
    assert "primary_item" not in schema["properties"]
    assert schema["required"] == ["name"]


def test_literal_of_enum_members_uses_member_values() -> None:
    class PaletteRecord(Document):
        accent: Literal[Color.RED, Color.BLUE]

    assert _property_schema(PaletteRecord, name="accent") == {
        "enum": ["red", "blue"]
    }


def test_sensitive_any_and_bare_containers_and_ipv6_translate() -> None:
    class FlexibleRecord(Document):
        secret_blob: Sensitive[Any]
        raw_list: list
        raw_set: set
        raw_dict: dict
        host_v6: ipaddress.IPv6Address

    properties = _validator_body(FlexibleRecord)["properties"]
    assert properties["secret_blob"] == {}
    assert properties["raw_list"] == {"bsonType": "array"}
    assert properties["raw_set"] == {"bsonType": "array"}
    assert properties["raw_dict"] == {"bsonType": "object"}
    assert properties["host_v6"] == {"bsonType": "string"}


# -- untranslatable vs translatable docs list ---------------------------------


class TupleFieldDoc(Document):
    value: tuple[int, str]


class NamedTupleFieldDoc(Document):
    value: Coordinates


class RecursiveFieldDoc(Document):
    value: TreeNodePart


class SecretStrFieldDoc(Document):
    value: SecretStr


class IntListDoc(Document):
    value: list[int]


class IntSetDoc(Document):
    value: set[int]


class IntDictDoc(Document):
    value: dict[str, int]


class DatetimeDoc(Document):
    value: dt.datetime


@pytest.mark.parametrize(
    "model",
    [TupleFieldDoc, NamedTupleFieldDoc, RecursiveFieldDoc, SecretStrFieldDoc],
    ids=["tuple", "NamedTuple", "recursive", "SecretStr"],
)
def test_untranslatable_docs_list_types_give_no_validator(
    model: type[Document],
) -> None:
    assert collection_validator([model]) is None


@pytest.mark.parametrize(
    "model",
    [IntListDoc, IntSetDoc, IntDictDoc, DatetimeDoc],
    ids=["list[int]", "set[int]", "dict[str, int]", "datetime"],
)
def test_control_types_do_get_a_validator(model: type[Document]) -> None:
    assert collection_validator([model]) is not None


# -- plain stored types (roundtrip + server rejection) ------------------------


class SensitiveTextDoc(Document):
    value: Sensitive[str]


class SensitiveIntDoc(Document):
    value: Sensitive[int]


class NewTypeCodeDoc(Document):
    value: AccountCode


class PathFieldDoc(Document):
    value: pathlib.Path


class HttpUrlFieldDoc(Document):
    value: HttpUrl


class AnyUrlFieldDoc(Document):
    value: AnyUrl


class Ipv4FieldDoc(Document):
    value: ipaddress.IPv4Address


class TypedMappingDoc(Document):
    value: Mapping[str, int]


class BareMappingDoc(Document):
    value: Mapping[Any, Any]


class SequenceIntDoc(Document):
    value: Sequence[int]


class DequeIntDoc(Document):
    value: collections.deque[int]


PLAIN_TYPE_CASES: dict[str, tuple[type[Document], Any, Any, Any]] = {
    "Sensitive[str]": (
        SensitiveTextDoc,
        Sensitive[str]("alpha"),
        5,
        Sensitive[str]("alpha"),
    ),
    "Sensitive[int]": (
        SensitiveIntDoc,
        Sensitive[int](5),
        "wrong",
        Sensitive[int](5),
    ),
    "NewType": (NewTypeCodeDoc, AccountCode(3), "wrong", AccountCode(3)),
    "Path": (
        PathFieldDoc,
        pathlib.Path("/a/b"),
        5,
        pathlib.Path("/a/b"),
    ),
    "HttpUrl": (
        HttpUrlFieldDoc,
        HttpUrl("https://example.com/x"),
        5,
        HttpUrl("https://example.com/x"),
    ),
    "AnyUrl": (
        AnyUrlFieldDoc,
        AnyUrl("ftp://example.com/x"),
        5,
        AnyUrl("ftp://example.com/x"),
    ),
    "IPv4Address": (
        Ipv4FieldDoc,
        ipaddress.IPv4Address("1.2.3.4"),
        5,
        ipaddress.IPv4Address("1.2.3.4"),
    ),
    "Mapping": (TypedMappingDoc, {"key": 1}, "wrong", {"key": 1}),
    "bare Mapping": (BareMappingDoc, {"key": 1}, "wrong", {"key": 1}),
    "Sequence": (SequenceIntDoc, (1, 2), "wrong", [1, 2]),
    "deque": (
        DequeIntDoc,
        collections.deque([1, 2]),
        "wrong",
        collections.deque([1, 2]),
    ),
}


@pytest.mark.parametrize("case_name", list(PLAIN_TYPE_CASES))
async def test_plain_stored_type_translates_and_enforces_bson_form(
    case_name: str,
) -> None:
    model, valid_value, wrong_value, expected_read = PLAIN_TYPE_CASES[
        case_name
    ]
    async with init(model, manage_schema=True) as env:
        collection_name = model.beanie_model.collection_name
        listed = [
            entry
            async for entry in await env.database.list_collections(
                filter={"name": collection_name}
            )
        ]
        assert listed
        assert listed[0].get("options", {}).get("validator")

        saved = await model(value=valid_value).insert()
        found = await model.get(saved.id)
        assert found is not None
        assert found.value == expected_read

        with pytest.raises(WriteError) as caught:
            await model.get_pymongo_collection().insert_one(
                {"value": wrong_value}
            )
        assert caught.value.code == 121


# -- field-shape type matrix (model save vs wrong raw BSON type) --------------


class IntMatrixDoc(Document):
    value: int


class FloatMatrixDoc(Document):
    value: float


class StrMatrixDoc(Document):
    value: str


class BoolMatrixDoc(Document):
    value: bool


class DatetimeMatrixDoc(Document):
    value: dt.datetime


class DateMatrixDoc(Document):
    value: dt.date


class TimeMatrixDoc(Document):
    value: dt.time


class TimedeltaMatrixDoc(Document):
    value: dt.timedelta


class DecimalMatrixDoc(Document):
    value: decimal.Decimal


class UuidMatrixDoc(Document):
    value: uuid.UUID


class BytesMatrixDoc(Document):
    value: bytes


class ObjectIdMatrixDoc(Document):
    value: PydanticObjectId


class OptionalIntMatrixDoc(Document):
    value: int | None


class ListIntMatrixDoc(Document):
    value: list[int]


class SetIntMatrixDoc(Document):
    value: set[int]


class FrozensetIntMatrixDoc(Document):
    value: frozenset[int]


class TupleMatrixDoc(Document):
    value: tuple[int, str]


class DictStrIntMatrixDoc(Document):
    value: dict[str, int]


class DictIntStrMatrixDoc(Document):
    value: dict[int, str]


class DictNestedIntMatrixDoc(Document):
    value: dict[str, dict[str, int]]


class DictOptionalIntMatrixDoc(Document):
    value: dict[str, int | None]


class DictUnionMatrixDoc(Document):
    value: dict[str, int | str]


class DictModelMatrixDoc(Document):
    value: dict[str, DetailPart]


class DictFloatMatrixDoc(Document):
    value: dict[str, float]


class DictDecimalMatrixDoc(Document):
    value: dict[str, decimal.Decimal]


class DictDateMatrixDoc(Document):
    value: dict[str, dt.date]


class LiteralMatrixDoc(Document):
    value: Literal["alpha", "beta"]


class StrEnumMatrixDoc(Document):
    value: LabelColor


class IntEnumMatrixDoc(Document):
    value: PriorityLevel


class NestedModelMatrixDoc(Document):
    value: DetailPart


class ListModelMatrixDoc(Document):
    value: list[DetailPart]


class UnionIntStrMatrixDoc(Document):
    value: int | str


class AnnotatedIntMatrixDoc(Document):
    value: Annotated[int, Field(gt=0)]


class DiscriminatedUnionMatrixDoc(Document):
    value: Annotated[CatPart | DogPart, Field(discriminator="kind")]


class AnyMatrixDoc(Document):
    value: Any


class DictAnyMatrixDoc(Document):
    value: dict[str, Any]


MATRIX_CASES: dict[str, tuple[type[Document], Any, Any]] = {
    "int": (IntMatrixDoc, 5, "five"),
    "float": (FloatMatrixDoc, 1.5, "wrong"),
    "str": (StrMatrixDoc, "alpha", 5),
    "bool": (BoolMatrixDoc, True, "yes"),
    "datetime": (
        DatetimeMatrixDoc,
        dt.datetime(2024, 1, 2, 3, 4, 5),
        "2024-01-02",
    ),
    "date": (DateMatrixDoc, dt.date(2024, 1, 2), "2024-01-02"),
    "time": (TimeMatrixDoc, dt.time(3, 4, 5), "03:04"),
    "timedelta": (TimedeltaMatrixDoc, dt.timedelta(seconds=90), "90s"),
    "Decimal": (DecimalMatrixDoc, decimal.Decimal("1.25"), "1.25"),
    "UUID": (UuidMatrixDoc, uuid.UUID(int=7), 7),
    "bytes": (BytesMatrixDoc, b"ab", "ab"),
    "ObjectId": (ObjectIdMatrixDoc, PydanticObjectId(), 5),
    "Optional[int]": (OptionalIntMatrixDoc, None, "wrong"),
    "list[int]": (ListIntMatrixDoc, [1, 2], ["wrong"]),
    "set[int]": (SetIntMatrixDoc, {1, 2}, ["wrong"]),
    "frozenset[int]": (FrozensetIntMatrixDoc, frozenset({1}), ["wrong"]),
    "tuple[int, str]": (TupleMatrixDoc, (1, "alpha"), ["alpha", 1]),
    "dict[str, int]": (DictStrIntMatrixDoc, {"key": 1}, {"key": "val"}),
    "dict[int, str]": (DictIntStrMatrixDoc, {1: "alpha"}, {"1": 5}),
    "dict[str, dict[str, int]]": (
        DictNestedIntMatrixDoc,
        {"key": {"nested": 1}},
        {"key": {"nested": "val"}},
    ),
    "dict[str, Optional[int]]": (
        DictOptionalIntMatrixDoc,
        {"key": None},
        {"key": "val"},
    ),
    "dict[str, Union[int, str]]": (
        DictUnionMatrixDoc,
        {"key": 1},
        {"key": 1.5},
    ),
    "dict[str, model]": (
        DictModelMatrixDoc,
        {"key": DetailPart(count=1)},
        {"key": {"count": "wrong"}},
    ),
    "dict[str, float]": (DictFloatMatrixDoc, {"key": 1}, {"key": "val"}),
    "dict[str, Decimal]": (
        DictDecimalMatrixDoc,
        {"key": decimal.Decimal("1.5")},
        {"key": "val"},
    ),
    "dict[str, date]": (
        DictDateMatrixDoc,
        {"key": dt.date(2024, 1, 2)},
        {"key": "val"},
    ),
    "Literal": (LiteralMatrixDoc, "alpha", "gamma"),
    "str Enum": (StrEnumMatrixDoc, LabelColor.RED, "green"),
    "int Enum": (IntEnumMatrixDoc, PriorityLevel.LOW, 9),
    "nested model": (
        NestedModelMatrixDoc,
        DetailPart(count=1),
        {"count": "wrong"},
    ),
    "list[model]": (
        ListModelMatrixDoc,
        [DetailPart(count=1)],
        [{"count": "wrong"}],
    ),
    "Union[int, str]": (UnionIntStrMatrixDoc, 5, 1.5),
    "Annotated Field gt": (AnnotatedIntMatrixDoc, 5, "wrong"),
    "discriminated union": (
        DiscriminatedUnionMatrixDoc,
        CatPart(kind="cat", lives=9),
        {"kind": "fish"},
    ),
    "Any": (AnyMatrixDoc, 1, None),
    "dict[str, Any]": (DictAnyMatrixDoc, {"key": [1, {"nested": 2}]}, 5),
}

# Documented limits: Any accepts any value; time is stored as a string so any
# string passes the schema; tuple gets no collection validator.
ACCEPTS_ANY_OF_KIND = frozenset({"Any", "time"})
NO_VALIDATOR_LABELS = frozenset({"tuple[int, str]"})


@pytest.mark.parametrize("label", sorted(MATRIX_CASES))
async def test_matrix_model_save_passes_and_wrong_raw_type_is_refused(
    label: str,
) -> None:
    model, valid_value, wrong_value = MATRIX_CASES[label]
    async with init(model, manage_schema=True) as env:
        collection_name = model.beanie_model.collection_name
        listed = [
            entry
            async for entry in await env.database.list_collections(
                filter={"name": collection_name}
            )
        ]
        has_validator = bool(
            listed and listed[0].get("options", {}).get("validator")
        )
        assert has_validator == (label not in NO_VALIDATOR_LABELS), label

        saved = await model(value=valid_value).insert()
        found = await model.get(saved.id)
        assert found is not None

        if label in ACCEPTS_ANY_OF_KIND or label in NO_VALIDATOR_LABELS:
            inserted = await model.get_pymongo_collection().insert_one(
                {"value": wrong_value}
            )
            assert inserted.inserted_id is not None
            return

        with pytest.raises(WriteError) as caught:
            await model.get_pymongo_collection().insert_one(
                {"value": wrong_value}
            )
        assert caught.value.code == 121, label
