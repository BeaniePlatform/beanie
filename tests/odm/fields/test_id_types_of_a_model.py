"""The type of the id of a document class (`id_type_of`) and the key of a text
turned into the id of that class (`id_from_text`): the helpers FastAPI and
GraphQL ask what the model says the id is, nothing guesses it from the text."""

import uuid

import pytest
from bson import ObjectId
from pydantic import BaseModel, Field

from beanie import Document
from beanie._odm.utils.id_type import id_from_text, id_type_of
from beanie.exceptions import ModelError
from beanie.fields import BeanieObjectId

pytestmark = pytest.mark.unit

OWNER_ID_TEXT = "5eb7cf5a86d9755df3a6c593"


class Owner(Document):
    name: str


class Booking(Document):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    guest: str


class Ticket(Document):
    id: int | None = None


class Label(Document):
    id: str


class Coupon(Document):
    code: int = Field(alias="id")


class DualKey(Document):
    id: int | str


class OptionalDualKey(Document):
    id: int | str | None = None


def test_the_id_type_of_a_document_with_the_default_id_is_the_object_id():
    assert id_type_of(Owner) is BeanieObjectId


def test_the_id_type_is_the_declared_type_of_the_id():
    assert id_type_of(Booking) is uuid.UUID
    assert id_type_of(Label) is str


def test_the_id_type_has_no_none_of_an_optional_id():
    assert id_type_of(Ticket) is int


def test_a_field_stored_under_the_key_id_is_not_the_id_of_the_document():
    assert id_type_of(Coupon) is BeanieObjectId


@pytest.mark.parametrize(
    "not_a_document",
    [pytest.param(BaseModel, id="a-model"), pytest.param(int, id="a-class")],
)
def test_a_class_that_has_no_id_has_no_id_type(not_a_document: type):
    assert id_type_of(not_a_document) is None


def test_a_text_of_24_hex_digits_becomes_an_object_id_for_an_object_id_model():
    key = id_from_text(Owner, OWNER_ID_TEXT)

    assert key == ObjectId(OWNER_ID_TEXT)
    assert type(key) is BeanieObjectId


def test_the_text_of_an_object_id_is_read_in_upper_case_too():
    key = id_from_text(Owner, OWNER_ID_TEXT.upper())

    assert key == ObjectId(OWNER_ID_TEXT)
    assert type(key) is BeanieObjectId


@pytest.mark.parametrize(
    "key",
    [pytest.param("zz", id="not-hex"), pytest.param(5, id="not-text")],
)
def test_a_key_that_is_not_an_id_text_is_returned_as_it_is(key: object):
    assert id_from_text(Owner, key) == key


def test_a_text_stays_a_text_when_the_model_says_the_id_is_a_string():
    assert id_from_text(Label, OWNER_ID_TEXT) == OWNER_ID_TEXT
    assert type(id_from_text(Label, OWNER_ID_TEXT)) is str


def test_a_uuid_text_is_not_turned_into_a_uuid():
    key = id_from_text(Booking, "00000000-0000-0000-0000-000000000001")

    assert key == "00000000-0000-0000-0000-000000000001"


def test_an_integer_text_is_not_turned_into_an_integer():
    assert id_from_text(Ticket, "12") == "12"


def test_id_from_text_returns_key_unchanged_for_a_class_without_an_id():
    assert id_from_text(BaseModel, OWNER_ID_TEXT) == OWNER_ID_TEXT
    assert type(id_from_text(BaseModel, OWNER_ID_TEXT)) is str


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(DualKey, id="two-type-union"),
        pytest.param(OptionalDualKey, id="optional-two-type-union"),
    ],
)
def test_a_multi_type_union_id_is_refused_with_a_hint(model: type[Document]):
    annotation = model.model_fields["id"].annotation
    with pytest.raises(ModelError) as caught:
        id_type_of(model)

    assert str(caught.value) == f"Unknown annotation {annotation!r}"
    assert caught.value.beanie_code == "model"
    assert (
        caught.value.beanie_hint
        == "Annotate id with one plain type, for example id: PydanticObjectId, with or without None."
    )
