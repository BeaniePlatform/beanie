"""Unit tests for model descriptions (`describe_models`), canonical
fingerprints, custom-field detection, and `model_spec` settings pins."""

import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
import warnings
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from enum import Enum, StrEnum
from types import SimpleNamespace
from typing import Annotated, Generic, Literal, NewType, TypeVar

import pytest
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    HttpUrl,
    PlainSerializer,
    Tag,
    computed_field,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic.alias_generators import to_camel

from beanie import Document, View
from beanie.actions import Insert, before_event
from beanie.exceptions import BeanieError
from beanie.fields import BackLink, Link, PydanticObjectId, Sensitive
from beanie.platform.introspection._description import (
    FORMAT,
    ModelDescriptionError,
    _hide_values,
    _ours,
    describe_models,
)
from beanie.platform.introspection._drift import compare_descriptions
from beanie.platform.introspection._models import from_models
from beanie.platform.introspection._spec import model_spec
from beanie.settings import Granularity, TimeSeriesConfig

pytestmark = pytest.mark.unit


# ------------------------------------------------------------------ shared models


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


class Customer(Document):
    name: str

    class Settings:
        name = "customers"


class VipCustomer(Document):
    name: str
    vip: bool = False

    class Settings:
        name = "customers"


class Order(Document):
    qty: int
    note: str = "x"
    customer: Link[Customer]
    status: Literal["new", "done"] = "new"
    total: Decimal

    class Settings:
        name = "orders"
        use_soft_delete = False


def entry_of(description, name):
    return next(m for m in description.data["models"] if m["class"] == name)


def problems_of(model_class):
    return {p.where: p.why for p in describe_models([model_class]).custom}


def is_short_version(value):
    return bool(re.fullmatch(r"\d+\.\d+", value))


# ------------------------------------------------------------------ description basics


def test_model_is_described_by_collection_class_and_fields():
    description = describe_models([Order])
    found = entry_of(description, "Order")
    assert found["collection"] == "orders"
    assert found["kind"] == "document"
    names = [f["name"] for f in found["fields"]]
    assert names == sorted(names)
    assert {"qty", "note", "customer", "status", "total"} <= set(names)
    assert "id" not in names
    by_name = {f["name"]: f for f in found["fields"]}
    assert by_name["qty"]["type"] == {"k": "int"}
    assert by_name["qty"]["required"] is True
    assert by_name["customer"]["type"] == {"k": "link", "to": "Customer"}
    assert by_name["status"]["type"] == {
        "k": "literal",
        "of": ["done", "new"],
    }
    assert by_name["total"]["type"] == {"k": "decimal"}


def test_alias_nullable_sensitive_and_settings_are_recorded():
    class AliasedOrder(Document):
        qty: int
        note: Sensitive[str | None] = None
        total: Decimal = Field(alias="amount")

        class Settings:
            name = "orders"
            use_soft_delete = True

    description = describe_models([AliasedOrder])
    found = entry_of(description, "AliasedOrder")
    fields = {f["name"]: f for f in found["fields"]}
    assert fields["total"]["alias"] == "amount"
    assert fields["note"]["nullable"] is True
    assert fields["note"]["type"] == {"k": "str"}
    assert fields["note"]["sensitive"] is True
    assert fields["qty"]["nullable"] is False
    assert fields["qty"]["sensitive"] is False
    assert "alias" not in fields["qty"]
    assert found["settings"]["use_soft_delete"] is True
    assert "deleted_key" in found["settings"]
    assert "use_revision" in found["settings"]
    assert "use_state_management" in found["settings"]


def test_linked_registered_document_is_described_too():
    description = describe_models([Order, Customer])
    assert {m["class"] for m in description.data["models"]} == {
        "Order",
        "Customer",
    }


def test_enums_and_nested_models_are_described_sorted():
    class ItemPart(BaseModel):
        color: Color

    class Box(Document):
        item: ItemPart
        colors: list[Color] = []

    description = describe_models([Box])
    nested = entry_of(description, "ItemPart")
    assert nested["kind"] == "model"
    color = {f["name"]: f for f in nested["fields"]}["color"]["type"]
    assert color["k"] == "enum"
    assert color["members"] == [["BLUE", "blue"], ["RED", "red"]]
    box = {f["name"]: f for f in entry_of(description, "Box")["fields"]}
    assert box["item"]["type"] == {"k": "model", "name": "ItemPart"}
    assert box["colors"]["type"]["k"] == "list"


def test_containers_unions_and_dicts_are_trees():
    class Mixed(Document):
        tags: set[str] = set()
        pairs: dict[str, int] = {}
        either: int | str = 0
        when: datetime | None = None
        ident: PydanticObjectId | None = None

    fields = {
        f["name"]: f
        for f in entry_of(describe_models([Mixed]), "Mixed")["fields"]
    }
    assert fields["tags"]["type"] == {"k": "set", "of": {"k": "str"}}
    assert fields["pairs"]["type"] == {
        "k": "dict",
        "key": {"k": "str"},
        "of": {"k": "int"},
    }
    assert fields["either"]["type"] == {
        "k": "union",
        "of": [{"k": "int"}, {"k": "str"}],
    }
    assert fields["when"]["type"] == {"k": "datetime"}
    assert fields["when"]["nullable"] is True
    assert fields["ident"]["type"] == {"k": "pydanticobjectid"}


def test_family_records_root_class_id_class_key_and_parent():
    class Animal(Document):
        name: str

        class Settings:
            is_root = True
            name = "animals"

    class Dog(Animal):
        barks: bool = True

    description = describe_models([Animal, Dog])
    root, child = entry_of(description, "Animal"), entry_of(description, "Dog")
    assert root["kind"] == "root"
    assert child["kind"] == "child"
    assert child["collection"] == "animals"
    assert root["class_id"] == "Animal"
    assert child["class_id"] == "Animal.Dog"
    assert root["class_key"] == "_class_id"
    assert child["parent"] == "Animal"


def test_duplicate_class_names_and_non_document_are_refused():
    def make_first():
        class Duplicate(Document):
            name: str

        return Duplicate

    def make_second():
        class Duplicate(Document):
            name: str

        return Duplicate

    with pytest.raises(ModelDescriptionError, match="Duplicate") as caught:
        describe_models([make_first(), make_second()])
    assert caught.value.beanie_hint

    with pytest.raises(
        ModelDescriptionError, match="not a Beanie document"
    ) as non_doc:
        describe_models([int])
    assert non_doc.value.beanie_hint

    assert issubclass(ModelDescriptionError, BeanieError)


# ------------------------------------------------------------------ fingerprint invariance & sensitivity


def test_code_doc_default_and_order_do_not_change_fingerprint():
    base = describe_models([Order]).fingerprint

    def make_variant(kind):
        if kind == "method":

            class Order(Document):
                qty: int
                note: str = "x"
                customer: Link[Customer]
                status: Literal["new", "done"] = "new"
                total: Decimal

                class Settings:
                    name = "orders"
                    use_soft_delete = False

                def shout(self):
                    return self.note.upper()

            return Order

        if kind == "hook":

            class Order(Document):
                qty: int
                note: str = "x"
                customer: Link[Customer]
                status: Literal["new", "done"] = "new"
                total: Decimal

                class Settings:
                    name = "orders"
                    use_soft_delete = False

                @before_event(Insert)
                def stamp(self):
                    self.note = "stamped"

            return Order

        if kind == "doc_and_default":

            class Order(Document):
                """A new docstring."""

                qty: int
                note: str = "different default"
                customer: Link[Customer]
                status: Literal["new", "done"] = "new"
                total: Decimal

                class Settings:
                    name = "orders"
                    use_soft_delete = False

            return Order

        if kind == "field_order":

            class Order(Document):
                status: Literal["new", "done"] = "new"
                customer: Link[Customer]
                note: str = "x"
                qty: int
                total: Decimal

                class Settings:
                    name = "orders"
                    use_soft_delete = False

            return Order

        class Order(Document):
            qty: int
            note: str = "x"
            customer: Link[Customer]
            status: Literal["new", "done"] = "new"
            total: Decimal

            class Settings:
                name = "orders"
                use_soft_delete = False

            @field_validator("note")
            @classmethod
            def check_note(cls, value):
                return value

        return Order

    for variant in (
        "method",
        "hook",
        "doc_and_default",
        "field_order",
        "validator",
    ):
        assert describe_models([make_variant(variant)]).fingerprint == base

    assert describe_models([make_variant("validator"), Customer]).custom
    assert (
        describe_models([Order, Customer]).fingerprint
        == describe_models([Customer, Order]).fingerprint
    )


def test_data_changes_and_custom_id_change_fingerprint():
    base = describe_models([Order]).fingerprint

    def make_changed(kind):
        if kind == "type":

            class Order(Document):
                qty: int
                note: str = "x"
                customer: Link[Customer]
                status: Literal["new", "done"] = "new"
                total: float

                class Settings:
                    name = "orders"
                    use_soft_delete = False

            return Order

        if kind == "alias":

            class Order(Document):
                qty: int
                note: str = "x"
                customer: Link[Customer]
                status: Literal["new", "done"] = "new"
                total: Decimal = Field(alias="amount")

                class Settings:
                    name = "orders"
                    use_soft_delete = False

            return Order

        if kind == "sensitive":

            class Order(Document):
                qty: int
                note: Sensitive[str] = "x"
                customer: Link[Customer]
                status: Literal["new", "done"] = "new"
                total: Decimal

                class Settings:
                    name = "orders"
                    use_soft_delete = False

            return Order

        if kind == "soft":

            class Order(Document):
                qty: int
                note: str = "x"
                customer: Link[Customer]
                status: Literal["new", "done"] = "new"
                total: Decimal

                class Settings:
                    name = "orders"
                    use_soft_delete = True

            return Order

        if kind == "extra":

            class Order(Document):
                qty: int
                note: str = "x"
                customer: Link[Customer]
                status: Literal["new", "done"] = "new"
                total: Decimal
                extra: int = 0

                class Settings:
                    name = "orders"
                    use_soft_delete = False

            return Order

        if kind == "renamed":

            class Order(Document):
                qty: int
                note: str = "x"
                customer: Link[Customer]
                state: Literal["new", "done"] = "new"
                total: Decimal

                class Settings:
                    name = "orders"
                    use_soft_delete = False

            return Order

        class Order(Document):
            qty: int
            note: str | None = "x"
            customer: Link[Customer]
            status: Literal["new", "done"] = "new"
            total: Decimal

            class Settings:
                name = "orders"
                use_soft_delete = False

        return Order

    for kind in (
        "type",
        "alias",
        "sensitive",
        "soft",
        "extra",
        "renamed",
        "nullable",
    ):
        assert describe_models([make_changed(kind)]).fingerprint != base

    one = describe_models([Order, Customer])
    other = describe_models([make_changed("type"), Customer])
    assert set(one.classes) == {"Order", "Customer"}
    assert one.classes["Customer"] == other.classes["Customer"]
    assert one.classes["Order"] != other.classes["Order"]
    assert one.fingerprint != other.fingerprint

    class OrderToVip(Document):
        qty: int
        note: str = "x"
        customer: Link[VipCustomer]
        status: Literal["new", "done"] = "new"
        total: Decimal

        class Settings:
            name = "orders"
            use_soft_delete = False

    assert (
        describe_models([OrderToVip, VipCustomer]).fingerprint
        != describe_models([Order, Customer]).fingerprint
    )


def test_custom_id_type_changes_fingerprint():
    def make_keyed(kind):
        if kind == "uuid":

            class KeyedRecord(Document):
                id: uuid.UUID = Field(default_factory=uuid.uuid4)
                qty: int = 0

                class Settings:
                    name = "keyed_records"

            return KeyedRecord

        if kind == "str":

            class KeyedRecord(Document):
                id: str = "key"
                qty: int = 0

                class Settings:
                    name = "keyed_records"

            return KeyedRecord

        class KeyedRecord(Document):
            qty: int = 0

            class Settings:
                name = "keyed_records"

        return KeyedRecord

    fp_uuid = describe_models([make_keyed("uuid")]).fingerprint
    fp_str = describe_models([make_keyed("str")]).fingerprint
    fp_default = describe_models([make_keyed("default")]).fingerprint
    assert fp_uuid != fp_default
    assert fp_uuid != fp_str
    assert fp_uuid == describe_models([make_keyed("uuid")]).fingerprint
    assert fp_default == describe_models([make_keyed("default")]).fingerprint


# ------------------------------------------------------------------ custom fields & edges


class Money:
    def __init__(self, value):
        self.value = value

    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler):
        from pydantic_core import core_schema

        return core_schema.no_info_plain_validator_function(cls)


class Marker:
    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler):
        return handler(source)


class MarkerInstance:
    def __get_pydantic_core_schema__(self, source, handler):
        return handler(source)


def test_custom_fields_validators_serializers_and_hooks_are_listed():
    class CustomDoc(Document):
        price: Money
        note: Annotated[str, BeforeValidator(str.strip)] = ""
        stamp: Annotated[int, PlainSerializer(lambda v: v)] = 0
        made: datetime = Field(default_factory=datetime.now)
        arbitrary: object = None

        @field_validator("note")
        @classmethod
        def check_note(cls, value):
            return value

        @model_validator(mode="after")
        def check_all(self):
            return self

        @computed_field
        @property
        def doubled(self) -> int:
            return self.stamp * 2

        @field_serializer("stamp")
        def ser_stamp(self, value):
            return value

    description = describe_models([CustomDoc])
    text = "\n".join(f"{p.where} {p.why}" for p in description.custom)
    for needle in (
        "CustomDoc.price",
        "not a plain type",
        "CustomDoc.note",
        "CustomDoc.stamp",
        "CustomDoc.made",
        "default_factory",
        "field_validator",
        "model_validator",
        "computed_field",
        "field_serializer",
    ):
        assert needle in text, needle

    fields = {
        f["name"]: f for f in entry_of(description, "CustomDoc")["fields"]
    }
    assert fields["price"]["type"]["k"] == "custom"
    assert fields["price"]["type"]["name"].endswith("Money")


def test_plain_models_container_factories_and_unregistered_links():
    assert describe_models([Order, Customer]).custom == ()

    class ContainerDoc(Document):
        items: list[int] = Field(default_factory=list)
        pairs: dict[str, int] = Field(default_factory=dict)

    assert describe_models([ContainerDoc]).custom == ()

    unregistered = describe_models([Order]).custom
    assert "Order.customer" in [p.where for p in unregistered]
    assert "Customer" in " ".join(p.why for p in unregistered)


def test_back_link_records_original_field():
    class Author(Document):
        books: list[BackLink["Book"]] = Field(
            default_factory=list,
            json_schema_extra={"original_field": "author"},
        )

    class Book(Document):
        author: Link[Author]

    description = describe_models([Author, Book])
    books = {f["name"]: f for f in entry_of(description, "Author")["fields"]}[
        "books"
    ]
    assert books["type"]["k"] == "list"
    assert books["type"]["of"] == {"k": "backlink", "to": "Book"}
    assert books["back_link"] == "author"


def test_annotated_markers_custom_schemas_missing_discriminator_and_init():
    class MarkedDoc(Document):
        direct: Annotated[str, Marker] = ""
        instance: Annotated[str, MarkerInstance()] = ""
        listed: list[Annotated[str, Marker]] = []
        optional: Annotated[str, Marker] | None = None

    found = describe_models([MarkedDoc]).custom
    assert {
        "MarkedDoc.direct",
        "MarkedDoc.instance",
        "MarkedDoc.listed",
        "MarkedDoc.optional",
    } <= {p.where for p in found}
    assert "a marker with its own schema" in "\n".join(p.why for p in found)

    class PlainAnnotated(Document):
        label: Annotated[str, Field(max_length=5)] = ""
        secret: Sensitive[str] = ""

    assert describe_models([PlainAnnotated]).custom == ()

    class CustomNestedPart(BaseModel):
        qty: int = 0

        @classmethod
        def __get_pydantic_core_schema__(cls, source, handler):
            return handler(source)

    class CustomEnum(Enum):
        FIRST = 1

        @classmethod
        def __get_pydantic_core_schema__(cls, source, handler):
            return handler(source)

    class FuzzyEnum(StrEnum):
        FIRST = "first"

        @classmethod
        def _missing_(cls, value):
            return cls.FIRST

    class SchemaHolder(Document):
        nested: CustomNestedPart
        enum_val: CustomEnum
        fuzzy: FuzzyEnum

    holder_probs = problems_of(SchemaHolder)
    assert "SchemaHolder.nested" in holder_probs or "CustomNestedPart" in str(
        holder_probs
    )
    assert "SchemaHolder.enum_val" in holder_probs
    assert "_missing_" in holder_probs["SchemaHolder.fuzzy"]

    class CatPart(BaseModel):
        kind: Literal["cat"] = "cat"

    class DogPart(BaseModel):
        kind: Literal["dog"] = "dog"

    def pick_pet(value):
        return "cat"

    class CallableDiscDoc(Document):
        pet: Annotated[
            Annotated[CatPart, Tag("cat")] | Annotated[DogPart, Tag("dog")],
            Discriminator(pick_pet),
        ]

    assert (
        "discriminator" in problems_of(CallableDiscDoc)["CallableDiscDoc.pet"]
    )

    class FieldDiscDoc(Document):
        pet: (
            Annotated[CatPart, Tag("cat")] | Annotated[DogPart, Tag("dog")]
        ) = Field(discriminator=Discriminator(pick_pet))

    assert "discriminator" in problems_of(FieldDiscDoc)["FieldDiscDoc.pet"]

    class NamedDiscDoc(Document):
        pets: list[
            Annotated[
                Annotated[CatPart, Tag("cat")]
                | Annotated[DogPart, Tag("dog")],
                Discriminator("kind"),
            ]
        ] = []

    assert describe_models([NamedDiscDoc]).custom == ()

    class PostInitDoc(Document):
        name: str = ""

        def model_post_init(self, context):
            self.name = self.name.strip()

    class CustomInitDoc(Document):
        name: str = ""

        def __init__(self, **data):
            super().__init__(**data)

    for model in (PostInitDoc, CustomInitDoc):
        probs = describe_models([model]).custom
        assert any(p.where.startswith(model.__name__) for p in probs)


def test_description_edge_cases_config_shadow_literals_and_types():
    with pytest.warns(DeprecationWarning, match="json_encoders"):

        class EncodedDoc(Document):
            model_config = ConfigDict(json_encoders={int: str})
            qty: int = 0

    assert "json_encoders" in problems_of(EncodedDoc)["EncodedDoc"]

    class ModelSerializerDoc(Document):
        qty: int = 0

        @model_serializer
        def out(self):
            return {"qty": self.qty}

    assert any(
        "model_serializer" in why
        for why in problems_of(ModelSerializerDoc).values()
    )

    with pytest.warns(UserWarning, match="shadows an attribute"):

        class ShadowDoc(Document):
            save: int = 0
            model_thing: int = 0

    shadow = problems_of(ShadowDoc)
    assert "attribute of a document" in shadow["ShadowDoc.save"]
    assert "attribute of a document" in shadow["ShadowDoc.model_thing"]

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Field name", UserWarning)

        class CountingDoc(Document):
            count: int = 0
            max: int = 0

        class CountingView(View):
            count: int = 0

            class Settings:
                source = CountingDoc
                pipeline = [{"$count": "count"}]

    refused = problems_of(CountingDoc)
    assert "attribute of a document" in refused["CountingDoc.count"]
    assert "attribute of a document" in refused["CountingDoc.max"]
    described = describe_models([CountingView]).data["models"][0]
    assert [field["name"] for field in described["fields"]] == ["count"]
    with pytest.warns(UserWarning, match="shadows an attribute"):
        breaking_view = type(View)(
            "BreakingView",
            (View,),
            {
                "__annotations__": {"find_one": int, "get_settings": int},
                "find_one": 0,
                "get_settings": 0,
                "__module__": __name__,
            },
        )
    breaking = problems_of(breaking_view)
    assert "attribute of a document" in breaking["BreakingView.find_one"]
    assert "attribute of a document" in breaking["BreakingView.get_settings"]

    class NoneFieldDoc(Document):
        empty: None = None

    assert (
        describe_models([NoneFieldDoc]).data["models"][0]["fields"][0][
            "nullable"
        ]
        is True
    )

    class BytesLiteralDoc(Document):
        raw: Literal[b"x"] = b"x"

    assert (
        "Literal holds bytes"
        in problems_of(BytesLiteralDoc)["BytesLiteralDoc.raw"]
    )

    UserId = NewType("UserId", int)

    class NewTypeDoc(Document):
        user_id: UserId = UserId(1)

    assert "not a plain type" in problems_of(NewTypeDoc)["NewTypeDoc.user_id"]

    class IterableDoc(Document):
        values: Iterable[int] = ()

    assert "not a plain type" in problems_of(IterableDoc)["IterableDoc.values"]

    T = TypeVar("T")

    class TaggedStr(str, Generic[T]):
        pass

    class TaggedDoc(Document):
        model_config = ConfigDict(arbitrary_types_allowed=True)
        tag: TaggedStr[int] = TaggedStr("x")

    assert describe_models([TaggedDoc]).data["models"][0]["fields"][0][
        "type"
    ] == {"k": "str"}

    class CustomInt(int):
        @classmethod
        def __get_pydantic_core_schema__(cls, source, handler):
            return handler(int)

    class CustomIntDoc(Document):
        qty: CustomInt = CustomInt(1)

    assert "not a plain type" in problems_of(CustomIntDoc)["CustomIntDoc.qty"]

    class DictSubclass(dict):
        pass

    class ListSubclass(list):
        pass

    class UrlAndSubclassesDoc(Document):
        model_config = ConfigDict(arbitrary_types_allowed=True)
        url: HttpUrl
        mapping: DictSubclass = DictSubclass()
        items: ListSubclass = ListSubclass()

    fields = {
        f["name"]: f["type"]
        for f in describe_models([UrlAndSubclassesDoc]).data["models"][0][
            "fields"
        ]
    }
    assert fields["url"] == {"k": "httpurl"}
    assert fields["mapping"] == {
        "k": "dict",
        "key": {"k": "any"},
        "of": {"k": "any"},
    }
    assert fields["items"] == {"k": "list", "of": {"k": "any"}}

    assert _ours(SimpleNamespace(func=None, cls_ref="beanie.x:1")) is True
    assert _ours(SimpleNamespace(func=None, cls_ref="app.x:1")) is False


def test_cell_variable_names_are_flagged_as_custom():
    class client(Document):
        qty: int = 0

    class db(Document):
        qty: int = 0

    class chart(Document):
        qty: int = 0

    class agg(Document):
        qty: int = 0

    for cls in (client, db, chart, agg):
        found = problems_of(cls)
        assert "name of a variable of the cell" in found[cls.__name__]


def test_sensitive_values_and_enum_object_values_are_redacted_or_safe():
    class Clearance(StrEnum):
        TOP = "top-secret-level"

    class LockedRecord(Document):
        kind: Sensitive[Literal["codeword-alpha", "codeword-beta"]]
        level: Sensitive[Clearance]
        flags: Sensitive[list[Literal["code-red", "code-blue"]]]
        open_kind: Literal["public-a", "public-b"]

    description = describe_models([LockedRecord])
    text = description.json
    assert "codeword" not in text
    assert "top-secret" not in text
    assert "code-" not in text
    assert "public-a" in text
    fields = {
        f["name"]: f for f in entry_of(description, "LockedRecord")["fields"]
    }
    assert fields["kind"]["type"] == {"k": "str"}
    assert fields["level"]["type"] == {"k": "str"}

    class OpaqueValue:
        pass

    def make_enum_holder():
        class ObjectEnum(Enum):
            FIRST = OpaqueValue()

        class EnumHolder(Document):
            choice: ObjectEnum

        return EnumHolder

    first = describe_models([make_enum_holder()])
    second = describe_models([make_enum_holder()])
    assert "0x" not in first.json
    assert " object at " not in first.json
    assert first.fingerprint == second.fingerprint
    assert first.custom


@pytest.mark.parametrize(
    "tree,hidden",
    [
        ({"k": "literal", "of": [True, False]}, {"k": "bool"}),
        ({"k": "literal", "of": [1, 2]}, {"k": "int"}),
        ({"k": "literal", "of": ["a", 1]}, {"k": "any"}),
        ({"k": "literal", "of": [None]}, {"k": "any"}),
        (
            {"k": "enum", "name": "E", "base": "plain", "members": [["A", 1]]},
            {"k": "any"},
        ),
        (
            {"k": "list", "of": {"k": "literal", "of": ["x"]}},
            {"k": "list", "of": {"k": "str"}},
        ),
        (
            {
                "k": "dict",
                "key": {"k": "literal", "of": ["x"]},
                "of": {"k": "literal", "of": [1]},
            },
            {"k": "dict", "key": {"k": "str"}, "of": {"k": "int"}},
        ),
        (
            {
                "k": "union",
                "of": [{"k": "literal", "of": ["x"]}, {"k": "int"}],
            },
            {"k": "union", "of": [{"k": "str"}, {"k": "int"}]},
        ),
        ({"k": "int"}, {"k": "int"}),
    ],
)
def test_hide_values_replaces_sensitive_literal_and_enum_values(tree, hidden):
    assert _hide_values(tree) == hidden


def test_alias_generator_is_recorded_as_final_alias():
    class CamelDoc(Document):
        model_config = ConfigDict(alias_generator=to_camel)
        first_name: str

    fields = {
        f["name"]: f
        for f in entry_of(describe_models([CamelDoc]), "CamelDoc")["fields"]
    }
    assert fields["first_name"]["alias"] == "firstName"


# ------------------------------------------------------------------ canonical JSON & cross-process stability


def test_canonical_json_sha256_version_and_no_addresses():
    class Café(Document):
        name: str

    description = describe_models([Café])
    text = description.json
    assert text.startswith(f'{{"v":{FORMAT},')
    assert " " not in text.replace("\\u", "")
    assert text.isascii()
    parsed = json.loads(text)
    assert parsed["v"] == FORMAT
    assert is_short_version(parsed["beanie"])
    assert text == json.dumps(
        parsed, sort_keys=False, separators=(",", ":"), ensure_ascii=True
    )

    pair = describe_models([Order, Customer])
    assert (
        pair.fingerprint
        == hashlib.sha256(pair.json.encode("ascii")).hexdigest()
    )
    assert "0x" not in pair.json
    assert " object at " not in pair.json
    assert "<" not in pair.json


SUBPROCESS_SCRIPT = """
from decimal import Decimal
from typing import Literal
from beanie import Document
from beanie.fields import Link
from beanie.platform.introspection._description import describe_models

class Customer(Document):
    name: str
    class Settings:
        name = "customers"

class Order(Document):
    qty: int
    note: str = "x"
    customer: Link[Customer]
    status: Literal["new", "done"] = "new"
    total: Decimal
    class Settings:
        name = "orders"
        use_soft_delete = False

print(describe_models([Order, Customer]).fingerprint)
"""


def test_fingerprint_is_stable_across_processes_and_hash_seeds():
    expected = describe_models([Order, Customer]).fingerprint
    seen = set()
    for seed in ("1", "2", "random"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        done = subprocess.run(
            [sys.executable, "-c", SUBPROCESS_SCRIPT],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        assert done.returncode == 0, done.stderr
        seen.add(done.stdout.strip())
    assert seen == {expected}


# ------------------------------------------------------------------ model_spec pins & settings


class LedgerAccount(Document):
    name: str
    balance: float = 0

    class Settings:
        name = "ledger_accounts"
        use_revision = True
        revision_key = "rev_key"
        use_soft_delete = True
        deleted_key = "gone_key"
        use_state_management = True
        keep_nulls = False
        indexes = ["name"]


class Fauna(Document):
    name: str

    class Settings:
        name = "fauna"
        is_root = True
        class_key = "_kind"


class Canine(Fauna):
    bark: bool = True

    class Settings:
        class_value = "dog"


class PupCanine(Canine):
    age_weeks: int = 8


class Feline(Fauna):
    lives: int = 9


class DefaultRecord(Document):
    name: str


class SingleRootBase(Document):
    name: str

    class Settings:
        name = "single_root_base"
        is_root = True


class SingleRootLeaf(SingleRootBase):
    size: int = 0


class CachedRecord(Document):
    name: str

    class Settings:
        name = "cached_records"
        use_cache = True
        validate_on_save = True


class MetricSeries(Document):
    ts: float = 0

    class Settings:
        name = "metric_series"
        timeseries = TimeSeriesConfig(
            time_field="ts", meta_field="name", granularity=Granularity.HOURS
        )


def test_model_spec_ir_and_description_pins():
    models = [LedgerAccount, Fauna, Canine, PupCanine, Feline]
    ir = from_models(models)
    facts = {
        c.name: (
            c.kind,
            c.source,
            [(f.name, f.required) for f in c.root.fields],
        )
        for c in ir.collections
    }
    assert facts == {
        "ledger_accounts": (
            "collection",
            "model",
            [
                ("balance", False),
                ("gone_key", False),
                ("name", True),
                ("rev_key", False),
            ],
        ),
        "fauna": (
            "collection",
            "model",
            [
                ("_kind", True),
                ("age_weeks", False),
                ("bark", False),
                ("lives", False),
                ("name", True),
            ],
        ),
    }

    fauna_ir = next(c for c in ir.collections if c.name == "fauna")
    key_field = fauna_ir.root.fields[0]
    assert key_field.name == "_kind"
    assert key_field.hints.enum_values == (
        "Fauna",
        "Fauna.Feline",
        "dog",
        "dog.PupCanine",
    )

    desc = describe_models(models)
    assert (
        desc.fingerprint == describe_models(list(reversed(models))).fingerprint
    )
    entries = {e["class"]: e for e in desc.data["models"]}
    assert entries["LedgerAccount"]["settings"] == {
        "deleted_key": "gone_key",
        "keep_nulls": False,
        "revision_key": "rev_key",
        "use_revision": True,
        "use_soft_delete": True,
        "use_state_management": True,
        "validate_on_save": False,
        "use_cache": False,
        "timeseries": None,
    }
    assert entries["LedgerAccount"]["kind"] == "document"
    assert entries["LedgerAccount"]["collection"] == "ledger_accounts"

    for name, kind, class_id, parent in (
        ("Fauna", "root", "Fauna", None),
        ("Canine", "child", "dog", "Fauna"),
        ("PupCanine", "child", "dog.PupCanine", "Canine"),
        ("Feline", "child", "Fauna.Feline", "Fauna"),
    ):
        entry = entries[name]
        assert entry["kind"] == kind
        assert entry["class_id"] == class_id
        assert entry["class_key"] == "_kind"
        assert entry["collection"] == "fauna"
        assert entry.get("parent") == parent


def test_model_spec_defaults_single_root_cache_validate_and_timeseries():
    default_models = [DefaultRecord, SingleRootBase, SingleRootLeaf]
    entries = {
        e["class"]: e for e in describe_models(default_models).data["models"]
    }
    assert entries["DefaultRecord"]["settings"] == {
        "deleted_key": None,
        "keep_nulls": True,
        "revision_key": None,
        "use_revision": False,
        "use_soft_delete": False,
        "use_state_management": False,
        "validate_on_save": False,
        "use_cache": False,
        "timeseries": None,
    }
    for name in ("SingleRootBase", "SingleRootLeaf"):
        assert entries[name]["class_key"] == "_class_id"
        assert entries[name]["collection"] == "single_root_base"
    assert (
        entries["SingleRootLeaf"]["class_id"]
        == "SingleRootBase.SingleRootLeaf"
    )

    ir = from_models(default_models)
    base_ir = next(c for c in ir.collections if c.name == "single_root_base")
    assert base_ir.root.fields[0].name == "_class_id"
    assert base_ir.root.fields[0].hints.enum_values == (
        "SingleRootBase",
        "SingleRootBase.SingleRootLeaf",
    )

    assert FORMAT == 2
    assert describe_models([LedgerAccount]).data["v"] == 2

    spec = model_spec(CachedRecord)
    assert spec.use_cache is True
    assert spec.validate_on_save is True
    assert spec.timeseries is None
    assert model_spec(LedgerAccount).use_cache is False
    expected_ts = {
        "time_field": "ts",
        "meta_field": "name",
        "granularity": "hours",
    }
    assert model_spec(MetricSeries).timeseries == expected_ts

    def settings_of(cls):
        return describe_models([cls]).data["models"][0]["settings"]

    assert settings_of(CachedRecord)["use_cache"] is True
    assert settings_of(CachedRecord)["validate_on_save"] is True
    assert settings_of(CachedRecord)["timeseries"] is None
    assert settings_of(LedgerAccount)["use_cache"] is False
    assert settings_of(MetricSeries)["timeseries"] == expected_ts
    assert (
        describe_models([CachedRecord]).fingerprint
        != describe_models([LedgerAccount]).fingerprint
    )

    admin = describe_models([CachedRecord]).data
    image = describe_models([CachedRecord]).data
    assert compare_descriptions(admin, image) == []
    image["models"][0]["settings"]["use_cache"] = False
    assert any(
        "setting use_cache" in line
        for line in compare_descriptions(admin, image)
    )

    old_image = describe_models([CachedRecord]).data
    old_image["v"] = 1
    (line,) = compare_descriptions(admin, old_image)
    assert "format 2" in line
    assert "format 1" in line
    assert "update" in line


def test_schema_code_detection_is_consistent_across_scalars_models_and_markers():
    class AnnotatedTrustedStr(str):
        __module__ = "annotated_types"

        @classmethod
        def __get_pydantic_core_schema__(cls, source, handler):
            return handler(str)

    class CoreTrustedInt(int):
        __module__ = "pydantic_core"

        @classmethod
        def __get_pydantic_core_schema__(cls, source, handler):
            return handler(int)

    class TrustedMarker:
        __module__ = "annotated_types"

        @classmethod
        def __get_pydantic_core_schema__(cls, source, handler):
            return handler(source)

    class TrustedNestedPart(BaseModel):
        __module__ = "pydantic_core"
        code: str

        @classmethod
        def __get_pydantic_core_schema__(cls, source, handler):
            return handler(source)

    class DerivedTrustedStr(AnnotatedTrustedStr):
        pass

    class DerivedTrustedInt(CoreTrustedInt):
        pass

    class DerivedTrustedPart(TrustedNestedPart):
        pass

    class TrustedSchemaRecord(Document):
        label: DerivedTrustedStr
        amount: DerivedTrustedInt
        tagged: Annotated[str, TrustedMarker]
        nested: DerivedTrustedPart

        class Settings:
            name = "trusted_schema_records"

    desc = describe_models([TrustedSchemaRecord])
    assert desc.custom == ()
    record = next(
        m for m in desc.data["models"] if m["class"] == "TrustedSchemaRecord"
    )
    fields = {f["name"]: f["type"] for f in record["fields"]}
    assert fields["label"] == {"k": "str"}
    assert fields["amount"] == {"k": "int"}
    assert fields["tagged"] == {"k": "str"}
    assert fields["nested"] == {"k": "model", "name": "DerivedTrustedPart"}

    class NoneModuleStr(str):
        __module__ = None

        @classmethod
        def __get_pydantic_core_schema__(cls, source, handler):
            return handler(str)

    class UntrustedScalarRecord(Document):
        raw: NoneModuleStr

        class Settings:
            name = "untrusted_scalar_records"

    untrusted = describe_models([UntrustedScalarRecord])
    assert any(
        c.where == "UntrustedScalarRecord.raw" for c in untrusted.custom
    )


def test_describe_models_handles_vartuple_fixed_tuple_and_repeated_nested_model():
    class AddressPart(BaseModel):
        city: str

    class DeliveryRecord(Document):
        scores: tuple[int, ...]
        pair: tuple[int, str]
        billing: AddressPart
        shipping: AddressPart

        class Settings:
            name = "delivery_records"

    desc = describe_models([DeliveryRecord])
    assert desc.custom == ()
    by_class = {m["class"]: m for m in desc.data["models"]}
    assert set(by_class) == {"DeliveryRecord", "AddressPart"}
    fields = {
        f["name"]: f["type"] for f in by_class["DeliveryRecord"]["fields"]
    }
    assert fields["scores"] == {"k": "vartuple", "of": {"k": "int"}}
    assert fields["pair"] == {"k": "tuple", "of": [{"k": "int"}, {"k": "str"}]}
    assert fields["billing"] == {"k": "model", "name": "AddressPart"}
    assert fields["shipping"] == {"k": "model", "name": "AddressPart"}


def test_type_node_kind_enum_is_shared_between_description_and_drift():
    import json
    from enum import StrEnum
    from typing import Any

    from beanie.platform.introspection._description import TypeNodeKind
    from beanie.platform.introspection._drift import (
        TypeNodeKind as DriftTypeNodeKind,
    )
    from beanie.platform.introspection._drift import compare_descriptions

    assert issubclass(TypeNodeKind, StrEnum)
    assert TypeNodeKind is DriftTypeNodeKind

    class KindEnum(StrEnum):
        OPEN = "open"
        CLOSED = "closed"

    class LeafPart(BaseModel):
        tag: str

    class TargetDoc(Document):
        title: str

        class Settings:
            name = "target_docs"

    class CompositeDoc(Document):
        items: list[str]
        mapping: dict[str, int]
        tags: set[str]
        pair: tuple[int, str]
        stream: tuple[int, ...]
        either: int | str | None = None
        choice: Literal["a", "b"] = "a"
        status: KindEnum = KindEnum.OPEN
        leaf: LeafPart
        ref: Link[TargetDoc]
        anything: Any = None

        class Settings:
            name = "composite_docs"

    desc = describe_models([CompositeDoc, TargetDoc])
    by_class = {m["class"]: m for m in desc.data["models"]}
    fields = {f["name"]: f["type"] for f in by_class["CompositeDoc"]["fields"]}
    expected_kinds = {
        "items": TypeNodeKind.LIST,
        "mapping": TypeNodeKind.DICT,
        "tags": TypeNodeKind.SET,
        "pair": TypeNodeKind.TUPLE,
        "stream": TypeNodeKind.VARTUPLE,
        "either": TypeNodeKind.UNION,
        "choice": TypeNodeKind.LITERAL,
        "status": TypeNodeKind.ENUM,
        "leaf": TypeNodeKind.MODEL,
        "ref": TypeNodeKind.LINK,
        "anything": TypeNodeKind.ANY,
    }
    for field_name, expected_kind in expected_kinds.items():
        actual_kind = fields[field_name]["k"]
        assert isinstance(actual_kind, TypeNodeKind), (
            field_name,
            type(actual_kind),
        )
        assert actual_kind is expected_kind

    roundtripped = json.loads(desc.json)
    assert compare_descriptions(desc.data, roundtripped) == []
