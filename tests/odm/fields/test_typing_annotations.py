"""The helpers that read an annotation (`beanie/_odm/utils/typing.py`): what a
type says about a field before any database is used. Plain functions over
typing objects and pydantic models."""

import datetime
import decimal
import functools
import operator
from typing import Annotated, Any, ForwardRef, Literal

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie._odm.utils.typing import (
    embedded_structures,
    extract_id_class,
    get_model_fields,
    holds_in_dict,
    is_model_class,
    unwrap_optional,
    value_kind,
    walk_annotation,
)
from beanie.exceptions import ModelError
from beanie.fields import BeanieObjectId, Link, PydanticObjectId

pytestmark = pytest.mark.unit

ID_ANNOTATION_HINT = (
    "Annotate id with one plain type, for example id: PydanticObjectId, "
    "with or without None."
)


class Address(BaseModel):
    city: str
    zip_code: str = Field(alias="zip")


class Parcel(BaseModel):
    label: str = Field("x", alias="lbl")
    address: Address = Address(city="a", zip="b")
    weight: int = 0
    fragile: bool = False
    note: str = ""
    items: list[int] = []


class Owner(Document):
    name: str


class Customer(Document):
    name: str


class Crate:
    pass


def typing_union(*members: Any) -> Any:
    """The union of the members, built at run time."""
    return functools.reduce(operator.or_, members)


@pytest.mark.parametrize(
    "annotation",
    [
        pytest.param(Parcel, id="a-model"),
        pytest.param(Owner, id="a-document"),
        pytest.param(BaseModel, id="the-base-model"),
    ],
)
def test_a_pydantic_model_class_is_a_model_class(annotation: Any):
    assert is_model_class(annotation) is True


@pytest.mark.parametrize(
    "annotation",
    [
        pytest.param(Parcel(), id="an-instance"),
        pytest.param(list[Parcel], id="a-list-of-models"),
        pytest.param(Parcel | None, id="an-optional-model"),
        pytest.param(typing_union(Parcel, None), id="a-typing-optional-model"),
        pytest.param(Annotated[Parcel, "x"], id="an-annotated-model"),
        pytest.param("Parcel", id="a-name"),
        pytest.param(None, id="none"),
        pytest.param(5, id="a-number"),
        pytest.param(int, id="an-int"),
        pytest.param(dict, id="a-dict"),
        pytest.param(Crate, id="a-plain-class"),
    ],
)
def test_anything_else_is_not_a_model_class(annotation: Any):
    assert is_model_class(annotation) is False


@pytest.mark.parametrize(
    "annotation, member",
    [
        pytest.param(typing_union(int, None), int, id="typing-optional"),
        pytest.param(int | None, int, id="pipe-with-none-last"),
        pytest.param(
            typing_union(None, int), int, id="typing-union-none-first"
        ),
        pytest.param(None | int, int, id="pipe-with-none-first"),
        pytest.param(
            typing_union(list[int], None), list[int], id="a-generic-member"
        ),
    ],
)
def test_an_optional_gives_its_one_member(annotation: Any, member: Any):
    assert unwrap_optional(annotation) == member


@pytest.mark.parametrize(
    "annotation",
    [
        pytest.param(int | str | None, id="three-members"),
        pytest.param(int | str, id="two-members-no-none"),
        pytest.param(typing_union(int, str, None), id="typing-three-members"),
        pytest.param(int, id="a-class"),
        pytest.param(list[int], id="a-list"),
        pytest.param(Annotated[int | None, "x"], id="an-annotated-optional"),
        pytest.param(None, id="none"),
        pytest.param(type(None), id="the-type-of-none"),
        pytest.param("text", id="a-text"),
    ],
)
def test_anything_that_is_not_an_optional_gives_none(annotation: Any):
    assert unwrap_optional(annotation) is None


@pytest.mark.parametrize(
    "annotation, kind",
    [
        pytest.param(datetime.date, "date", id="a-date"),
        pytest.param(
            datetime.datetime | None, "date", id="an-optional-datetime"
        ),
        pytest.param(int, "number", id="an-int"),
        pytest.param(float, "number", id="a-float"),
        pytest.param(decimal.Decimal, "number", id="a-decimal"),
        pytest.param(int | None, "number", id="an-optional-int"),
        pytest.param(bool, None, id="a-bool"),
        pytest.param(bool | None, None, id="an-optional-bool"),
        pytest.param(int | str, None, id="a-union-of-kinds"),
        pytest.param(list[int], None, id="a-list"),
        pytest.param(str, None, id="a-text"),
    ],
)
def test_the_kind_of_a_value_is_date_number_or_nothing(
    annotation: Any, kind: str | None
):
    assert value_kind(annotation) == kind


def test_the_fields_of_a_class_are_listed_in_declaration_order():
    names = ["label", "address", "weight", "fragile", "note", "items"]

    assert list(get_model_fields(Parcel)) == names


def test_the_fields_of_an_instance_are_the_fields_of_its_class():
    names = ["label", "address", "weight", "fragile", "note", "items"]

    assert list(get_model_fields(Parcel())) == names


def test_a_field_keeps_its_alias_in_the_field_info():
    assert get_model_fields(Parcel)["label"].alias == "lbl"


@pytest.mark.parametrize(
    "annotation, expected",
    [
        pytest.param(int, int, id="int"),
        pytest.param(str, str, id="str"),
        pytest.param(typing_union(int, None), int, id="typing-optional"),
        pytest.param(int | None, int, id="pipe-with-none-last"),
        pytest.param(None | int, int, id="pipe-with-none-first"),
        pytest.param(typing_union(None, str), str, id="none-first"),
        pytest.param(
            typing_union(PydanticObjectId, None), BeanieObjectId, id="an-id"
        ),
        pytest.param(Crate, Crate, id="a-plain-class"),
        pytest.param(Annotated[int, "x"], int, id="an-annotated-class"),
        pytest.param(typing_union(Crate, None), Crate, id="an-optional-class"),
    ],
)
def test_an_id_annotation_stands_for_one_plain_class(
    annotation: Any, expected: type
):
    assert extract_id_class(annotation) is expected


@pytest.mark.parametrize(
    "annotation",
    [
        pytest.param(typing_union(list[int], None), id="an-optional-list"),
        pytest.param(list[list[int]], id="a-list-of-lists"),
        pytest.param(typing_union(list[int], int), id="a-list-before-a-class"),
        pytest.param(
            typing_union(str, int), id="a-typing-union-of-two-classes"
        ),
        pytest.param(
            typing_union(str, None, int),
            id="a-typing-union-of-two-classes-with-none",
        ),
        pytest.param(int | str, id="a-pipe-union-of-two-classes"),
        pytest.param(
            int | str | None, id="a-pipe-union-of-two-classes-with-none"
        ),
        pytest.param(Literal[1], id="a-literal-number"),
        pytest.param(Literal["a", "b"], id="a-literal-text"),
        pytest.param(list[None], id="a-list-of-none"),
        pytest.param(ForwardRef("Later"), id="a-forward-reference"),
        pytest.param(None, id="none"),
        pytest.param("text", id="a-text"),
        pytest.param(5, id="a-number"),
        pytest.param(Crate(), id="an-instance"),
        pytest.param(Annotated[int | None, "x"], id="an-annotated-optional"),
    ],
)
def test_an_id_annotation_that_is_not_one_plain_class_is_refused_with_a_hint(
    annotation: Any,
):
    with pytest.raises(ModelError) as caught:
        extract_id_class(annotation)

    assert str(caught.value) == f"Unknown annotation {annotation!r}"
    assert caught.value.beanie_hint == ID_ANNOTATION_HINT
    assert caught.value.beanie_code == "model"
    assert isinstance(caught.value, ValueError)


def test_the_refusal_of_an_id_annotation_names_the_annotation():
    with pytest.raises(ModelError) as caught:
        extract_id_class("text")

    assert str(caught.value) == "Unknown annotation 'text'"


def test_a_walk_through_a_list_finds_the_target_of_a_link():
    walked = list(walk_annotation(list[Link[Customer]] | None))

    assert walked == [(True, Customer)]


def test_a_walk_finds_an_embedded_class_with_fields():
    assert list(walk_annotation(list[Address])) == [(False, Address)]


def test_the_embedded_structures_of_a_field_are_its_models_that_are_no_documents():
    assert embedded_structures(list[Address] | None) == [Address]


def test_a_link_and_a_document_are_no_embedded_structures():
    assert embedded_structures(Link[Customer]) == []
    assert embedded_structures(list[Customer]) == []


def test_a_model_is_held_in_a_dict_when_it_is_a_dict_value():
    assert holds_in_dict(dict[str, Address], Address) is True


def test_a_model_is_held_in_a_dict_inside_a_list_and_an_optional():
    assert holds_in_dict(list[dict[str, Address]] | None, Address) is True


def test_a_model_in_a_list_is_not_held_in_a_dict():
    assert holds_in_dict(list[Address], Address) is False
