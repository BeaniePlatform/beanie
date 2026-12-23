"""docs/odm/sensitive.md: JSON schema of `Sensitive[T]` in validation mode
(inner type with `writeOnly: true`) and serialization mode (masked string with
`format: password` and `writeOnly: true`), and `BeanieObjectId` schema using
`examples`."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Sensitive

pytestmark = pytest.mark.unit


class PinAccount(BaseModel):
    pin: Sensitive[int]
    note: Sensitive[str] = Sensitive("default-note")


class ItemRecord(Document):
    name: str = ""


def test_the_input_schema_is_the_inner_type_and_write_only():
    properties = PinAccount.model_json_schema(mode="validation")["properties"]
    assert properties["pin"]["type"] == "integer"
    assert properties["pin"]["writeOnly"] is True
    assert properties["note"]["type"] == "string"
    assert properties["note"]["writeOnly"] is True


def test_the_output_schema_is_a_masked_password_string():
    properties = PinAccount.model_json_schema(mode="serialization")[
        "properties"
    ]
    assert properties["pin"]["type"] == "string"
    assert properties["pin"]["format"] == "password"
    assert properties["pin"]["writeOnly"] is True
    assert properties["note"]["type"] == "string"
    assert properties["note"]["format"] == "password"
    assert properties["note"]["writeOnly"] is True


def test_the_id_schema_has_examples_not_example():
    schema = ItemRecord.model_json_schema()["$defs"]["BeanieObjectId"]
    assert "example" not in schema
    assert len(schema["examples"]) == 1
