"""A custom id without a default is a required field: building the document
without it is a Pydantic error that names the field `id`, the name the user
declared."""

import pytest
from pydantic import ValidationError

from beanie import Document

pytestmark = pytest.mark.unit


class Booking(Document):
    id: str
    label: str


def test_a_missing_required_id_is_an_error_at_the_field_id():
    with pytest.raises(ValidationError) as caught:
        Booking(label="x")

    (error,) = caught.value.errors()
    assert error["type"] == "missing"
    assert error["loc"] == ("id",)
    assert error["msg"] == "Field required"


def test_a_given_id_builds_the_document():
    booking = Booking(id="b1", label="x")

    assert booking.id == "b1"
