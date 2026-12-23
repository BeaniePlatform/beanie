"""docs/odm/defining-a-document.md "Fields": a `PydanticObjectId` field takes an
ObjectId or 24 hex digits; any other value is refused with a `ValidationError`
whose cause is an `ObjectIdError` that carries a message and a hint, and `None`
is an error for a required field."""

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from beanie.exceptions import BeanieError, ObjectIdError, UsageError
from beanie.fields import PydanticObjectId

pytestmark = pytest.mark.contract

NOT_AN_ID = "expected an ObjectId or exactly 24 hex digits"
NOT_AN_ID_HINT = "Pass an ObjectId or a text of 24 hex digits."
JSON_NOT_TEXT_HINT = "Pass a text of 24 hex digits."


class Holder(BaseModel):
    ref: PydanticObjectId


class MaybeHolder(BaseModel):
    ref: PydanticObjectId | None = None


def the_cause_of(error: ValidationError) -> ObjectIdError:
    cause = error.errors()[0]["ctx"]["error"]
    assert isinstance(cause, ObjectIdError)
    return cause


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(None, id="none"),
        pytest.param("test", id="a-word"),
        pytest.param(5, id="a-number"),
        pytest.param("5eb7cf5a86d9755df3a6c59", id="too-few-digits"),
        pytest.param(b"abc", id="short-bytes"),
        pytest.param([1], id="a-list"),
    ],
)
def test_a_python_value_that_is_not_an_id_is_refused_with_text_and_hint(
    value: Any,
):
    with pytest.raises(ValidationError) as caught:
        Holder(ref=value)

    error = caught.value.errors()[0]
    cause = the_cause_of(caught.value)
    assert error["type"] == "value_error"
    assert error["msg"] == f"Value error, {NOT_AN_ID}"
    assert str(cause) == NOT_AN_ID
    assert cause.beanie_hint == NOT_AN_ID_HINT
    assert cause.beanie_code == "object_id"


def test_bytes_that_are_not_utf8_text_are_refused_with_their_own_hint():
    with pytest.raises(ValidationError) as caught:
        Holder(ref=b"\xff" * 24)

    cause = the_cause_of(caught.value)
    assert caught.value.errors()[0]["type"] == "value_error"
    assert str(cause) == "the bytes do not hold UTF-8 text"
    assert cause.beanie_hint == (
        "Pass the bytes of a UTF-8 text with 24 hex digits."
    )
    assert cause.beanie_code == "object_id"


def test_the_error_of_an_id_is_a_usage_error_and_a_value_error():
    with pytest.raises(ValidationError) as caught:
        Holder(ref="test")

    cause = the_cause_of(caught.value)
    assert isinstance(cause, UsageError)
    assert isinstance(cause, BeanieError)
    assert isinstance(cause, ValueError)
    assert isinstance(cause, TypeError)


def test_none_is_taken_by_an_optional_field():
    assert MaybeHolder(ref=None).ref is None


def test_a_json_text_that_is_not_an_id_is_refused_with_text_and_hint():
    with pytest.raises(ValidationError) as caught:
        Holder.model_validate_json('{"ref": "zz"}')

    error = caught.value.errors()[0]
    cause = the_cause_of(caught.value)
    assert error["type"] == "value_error"
    assert str(cause) == NOT_AN_ID
    assert cause.beanie_hint == NOT_AN_ID_HINT
    assert cause.beanie_code == "object_id"


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param('{"ref": 5}', id="a-number"),
        pytest.param('{"ref": null}', id="null"),
    ],
)
def test_a_json_value_that_is_not_a_text_is_refused_with_a_hint(payload: str):
    with pytest.raises(ValidationError) as caught:
        Holder.model_validate_json(payload)

    cause = the_cause_of(caught.value)
    assert caught.value.errors()[0]["type"] == "value_error"
    assert cause.beanie_hint == JSON_NOT_TEXT_HINT
    assert cause.beanie_code == "object_id"


def test_json_null_is_taken_by_an_optional_field():
    assert MaybeHolder.model_validate_json('{"ref": null}').ref is None
