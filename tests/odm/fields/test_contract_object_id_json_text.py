"""docs/odm/defining-a-document.md "Fields": a JSON value that is not a text of
24 hex digits is refused with an error that names the JSON kind of the value
(null, number, array), not a Python class."""

import pytest
from pydantic import BaseModel, ValidationError

from beanie.exceptions import ObjectIdError
from beanie.fields import PydanticObjectId

pytestmark = pytest.mark.contract


class Holder(BaseModel):
    ref: PydanticObjectId


@pytest.mark.xfail(
    strict=True,
    raises=pytest.fail.Exception,
    reason="the error of a JSON value that is not a text must name the JSON kind (null, number, array), not the Python class",
)
@pytest.mark.parametrize(
    "payload, kind",
    [
        pytest.param('{"ref": null}', "null", id="null"),
        pytest.param('{"ref": 5}', "number", id="a-number"),
        pytest.param('{"ref": [1]}', "array", id="an-array"),
    ],
)
def test_a_json_value_that_is_not_a_text_is_named_by_its_json_kind(
    payload: str, kind: str
):
    with pytest.raises(ValidationError) as caught:
        Holder.model_validate_json(payload)

    cause = caught.value.errors()[0]["ctx"]["error"]
    assert isinstance(cause, ObjectIdError)
    if str(cause) != f"expected a text of exactly 24 hex digits, got {kind}":
        pytest.fail(
            f"the message is {str(cause)!r}, the JSON kind {kind!r} is expected"
        )
    assert cause.beanie_hint == "Pass a text of 24 hex digits."
