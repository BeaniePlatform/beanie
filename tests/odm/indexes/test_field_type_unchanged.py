"""The mark does not change the field: `Annotated[T, Indexed(...)]` validates,
converts and describes itself exactly as `T` (docs/odm/indexes.md "Index on
one field": the form to use, with any type)."""

from typing import Annotated

import pytest
from pydantic import BaseModel, ValidationError

from beanie.fields import Indexed, PydanticObjectId

pytestmark = pytest.mark.unit

STORED_ID = "5eb7cf5a86d9755df3a6c593"


class Box(BaseModel):
    count: Annotated[int, Indexed(unique=True)]
    label: Annotated[str, Indexed()] = ""
    flag: Annotated[bool, Indexed()] = False
    oid: Annotated[PydanticObjectId, Indexed()] | None = None


def test_a_marked_field_validates_and_converts_as_the_plain_type():
    box = Box(count="5", label="a", flag=True)

    assert box.count == 5
    assert type(box.count) is int
    assert type(box.label) is str
    assert box.flag is True
    assert type(Box.model_validate_json('{"count": 5}').count) is int
    with pytest.raises(ValidationError):
        Box(count="x")
    with pytest.raises(ValidationError):
        Box(count=1, label=5)
    with pytest.raises(ValidationError):
        Box(count=1, flag="maybe")


def test_a_marked_field_of_a_type_with_its_own_schema_keeps_it():
    box = Box(count=1, oid=STORED_ID)

    assert box.oid == PydanticObjectId(STORED_ID)
    assert type(box.oid) is PydanticObjectId
    with pytest.raises(ValidationError):
        Box(count=1, oid="nope")


def test_a_marked_field_has_the_json_schema_of_the_plain_type():
    properties = Box.model_json_schema()["properties"]

    assert properties["count"] == {"title": "Count", "type": "integer"}
    assert properties["label"] == {
        "default": "",
        "title": "Label",
        "type": "string",
    }
    assert properties["flag"]["type"] == "boolean"
