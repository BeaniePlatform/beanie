"""The keys and the shapes of the fields of a model (`beanie/_odm/utils/
field_shapes.py`): the key a document stores a field under, the keys a model
that only reads rows reads it from, the shape of an annotation, and the
description of the classes that the field plan of the core takes."""

import collections.abc
from typing import Annotated, Any, ForwardRef

import pytest
from pydantic import AliasChoices, AliasPath, BaseModel, Field

from beanie import Document
from beanie._odm.utils.field_shapes import (
    class_key,
    describe,
    field_key,
    model_class_of,
    read_keys_of_field,
    shape_of,
    stored_key,
    validation_keys,
)
from beanie.fields import BackLink, Link, Sensitive
from tests.support.database import init

pytestmark = pytest.mark.unit


class Reading(BaseModel):
    weight: int = Field(alias="wt", validation_alias="in_weight")
    height: int = Field(validation_alias=AliasChoices("ht", "tall"))
    depth: int = Field(validation_alias=AliasPath("dims", 0))
    width: int


class Pallet(BaseModel):
    weight: int


class Warehouse(Document):
    city: str


class Address(BaseModel):
    city: str
    zip_code: str = Field(alias="zip")


class Customer(Document):
    name: str


class Coupon(Document):
    code: int = Field(alias="id")


class Order(Document):
    title: str = Field(alias="name")
    ship_to: Address | None = None
    customer: Link[Customer] | None = None
    notes: dict[str, Address] = {}


class Looser(BaseModel):
    model_config = {"extra": "allow"}

    name: str


def field_of(name: str):
    return Reading.model_fields[name]


@pytest.mark.parametrize(
    "name, field, stored, read, read_by_name",
    [
        pytest.param(
            "weight",
            "in_weight",
            "wt",
            ["in_weight"],
            ["in_weight", "weight"],
            id="a-text-validation-alias-and-an-alias",
        ),
        pytest.param(
            "height",
            "height",
            "height",
            ["ht", "tall"],
            ["ht", "tall", "height"],
            id="alias-choices",
        ),
        pytest.param(
            "depth",
            "depth",
            "depth",
            ["dims"],
            ["dims", "depth"],
            id="an-alias-path",
        ),
        pytest.param(
            "width", "width", "width", ["width"], ["width"], id="no-alias"
        ),
    ],
)
def test_the_keys_of_a_field_are_decided_by_its_aliases(
    name: str,
    field: str,
    stored: str,
    read: list[str],
    read_by_name: list[str],
):
    info = field_of(name)

    assert field_key(name, info) == field
    assert stored_key(name, info.alias) == stored
    assert read_keys_of_field(name, info) == read
    assert read_keys_of_field(name, info, by_name=True) == read_by_name


def test_collection_validator_uses_the_stored_key_of_an_aliased_field():
    from beanie._odm.utils.init.schema import collection_validator

    class AliasedParcel(Document):
        weight: int = Field(alias="wt")

    validator = collection_validator([AliasedParcel])
    assert validator is not None
    assert "wt" in validator["$jsonSchema"]["properties"]
    assert "weight" not in validator["$jsonSchema"]["properties"]


def test_the_keys_of_a_validation_alias_are_its_names_or_none():
    assert validation_keys("in_weight") == ["in_weight"]
    assert validation_keys(AliasChoices("ht", "tall")) == ["ht", "tall"]
    assert validation_keys(AliasPath("dims", 0)) == ["dims"]
    assert validation_keys(None) == []


def key_of(model: type) -> str:
    return f"{model.__module__}.{model.__qualname__}"


def shape_and_found(annotation: Any) -> tuple[Any, list[type]]:
    found: list[type] = []
    return shape_of(annotation, found.append), found


PALLET = ("model", key_of(Pallet))


@pytest.mark.parametrize(
    "annotation, shape",
    [
        pytest.param(int, ("plain",), id="a-scalar"),
        pytest.param(int | None, ("plain",), id="an-optional-scalar"),
        pytest.param(Any, ("any",), id="any"),
        pytest.param(list[str], ("list", ("plain",)), id="a-list-of-scalars"),
        pytest.param(set[int], ("list", ("plain",)), id="a-set"),
        pytest.param(
            collections.abc.Sequence[Pallet], ("list", PALLET), id="a-sequence"
        ),
        pytest.param(dict[str, Pallet], ("dict", PALLET), id="a-dict"),
        pytest.param(dict, ("any",), id="a-bare-dict"),
        pytest.param(list, ("list", ("any",)), id="a-bare-list"),
        pytest.param(
            tuple[int, ...], ("list", ("plain",)), id="a-variable-tuple"
        ),
        pytest.param(Pallet | None, PALLET, id="an-optional-model"),
        pytest.param(
            Pallet | int | None,
            ("union", [PALLET, ("plain",)]),
            id="a-union-with-a-model",
        ),
        pytest.param(int | str, ("plain",), id="a-union-of-scalars"),
        pytest.param(
            Annotated[list[Pallet], "x"],
            ("list", PALLET),
            id="an-annotated-list",
        ),
        pytest.param(Sensitive[Pallet] | None, PALLET, id="a-sensitive-model"),
        pytest.param("Later", ("plain",), id="a-text"),
        pytest.param(
            ForwardRef("Later"), ("plain",), id="a-forward-reference"
        ),
    ],
)
def test_the_shape_of_an_annotation_is_what_the_field_plan_needs(
    annotation: Any, shape: Any
):
    assert shape_and_found(annotation)[0] == shape


def test_a_fixed_tuple_is_a_value_of_any_shape():
    assert shape_and_found(tuple[int, str])[0] == ("any",)


def test_a_link_and_a_backlink_name_the_target_document():
    target = ("link", key_of(Warehouse))

    assert shape_and_found(Link[Warehouse] | None)[0] == target
    assert shape_and_found(list[BackLink[Warehouse]])[0] == (
        "list",
        ("backlink", key_of(Warehouse)),
    )


@pytest.mark.parametrize(
    "annotation",
    [
        pytest.param(collections.abc.Sequence[Pallet], id="a-sequence"),
        pytest.param(dict[str, Pallet], id="a-dict"),
        pytest.param(Pallet | int | None, id="a-union"),
    ],
)
def test_the_shape_tells_the_model_it_names(annotation: Any):
    assert shape_and_found(annotation)[1] == [Pallet]


def test_the_shape_of_a_link_tells_the_target_it_names():
    assert shape_and_found(Link[Warehouse])[1] == [Warehouse]
    assert shape_and_found(int | None)[1] == []


def test_the_first_model_of_an_annotation_is_its_model_class():
    assert model_class_of(list[Pallet] | None) is Pallet
    assert model_class_of(Link[Warehouse]) is Warehouse


def test_an_annotation_without_a_model_has_no_model_class():
    assert model_class_of(int) is None


def test_the_key_of_a_class_is_its_module_and_its_name():
    assert class_key(Pallet) == key_of(Pallet)


def test_the_description_names_the_classes_that_the_fields_name():
    described = describe([Order])

    assert set(described) == {
        key_of(Order),
        key_of(Address),
        key_of(Customer),
    }


def test_the_description_of_a_document_lists_attribute_key_and_shape():
    order = describe([Order])[key_of(Order)]

    assert order["name"] == "Order"
    assert order["extra"] is False
    assert order["meta"] == {}
    assert order["fields"][0] == ("id", "_id", ("plain",))
    # index 1 is the revision field: its pre-init value is an open question
    assert order["fields"][2:] == [
        ("title", "name", ("plain",)),
        ("ship_to", "ship_to", ("model", key_of(Address))),
        ("customer", "customer", ("link", key_of(Customer))),
        ("notes", "notes", ("dict", ("model", key_of(Address)))),
    ]


def test_the_description_of_an_embedded_model_uses_the_stored_keys():
    address = describe([Order])[key_of(Address)]

    assert address["fields"] == [
        ("city", "city", ("plain",)),
        ("zip_code", "zip", ("plain",)),
    ]


def test_a_model_that_allows_extra_fields_says_so():
    assert describe([Looser])[key_of(Looser)]["extra"] is True


def test_a_field_stored_under_the_key_id_and_the_id_are_told_apart():
    fields = describe([Coupon])[key_of(Coupon)]["fields"]

    assert ("code", "id", ("plain",)) in fields
    assert ("id", "_id", ("plain",)) in fields


async def test_after_init_the_description_holds_the_keys_of_the_meta_fields():
    async with init(Order, Customer):
        order = describe([Order])[key_of(Order)]

    assert order["meta"] == {
        "class_id": "_class_id",
        "revision_id": "_revision_id",
        "deleted_at": "_deleted_at",
    }
    assert ("beanie_revision_id", "_revision_id", ("plain",)) in order[
        "fields"
    ]
