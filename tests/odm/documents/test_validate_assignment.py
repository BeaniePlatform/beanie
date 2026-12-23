"""The Pydantic configuration of the class is honoured: with
`validate_assignment=True` a wrong value is refused at assignment."""

import pytest
from pydantic import ConfigDict, ValidationError

from beanie import Document

pytestmark = pytest.mark.unit


class Checked(Document):
    model_config = ConfigDict(validate_assignment=True)

    quantity: int


def test_assigning_a_wrong_value_raises_when_assignment_is_validated():
    document = Checked(quantity=2)

    with pytest.raises(ValidationError):
        document.quantity = "wrong"
