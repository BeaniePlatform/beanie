"""A text for a `BsonBinary` field is base64: a text that is not base64 is
refused with the typed error `binary_needs_base64` and an example, it never
becomes empty or changed bytes."""

import json

import bson
import pytest
from pydantic import BaseModel, ValidationError

from beanie.fields import BsonBinary

pytestmark = pytest.mark.contract


class Blob(BaseModel):
    data: BsonBinary


NOT_BASE64 = ["!!", "====", "=", "éé", "ab cd", "ab\n", "-_8=", "a==="]


@pytest.mark.parametrize("text", NOT_BASE64)
def test_a_text_that_is_not_base64_is_refused(text):
    with pytest.raises(ValidationError) as caught:
        Blob(data=text)

    error = caught.value.errors()[0]
    assert error["type"] == "binary_needs_base64"
    assert error["msg"].startswith("Base64 decoding error")
    assert error["msg"].endswith(
        "A text for a binary field is base64, for example '//4='."
    )


@pytest.mark.parametrize("text", NOT_BASE64)
def test_a_json_text_that_is_not_base64_is_refused_the_same_way(text):
    with pytest.raises(ValidationError) as caught:
        Blob.model_validate_json(json.dumps({"data": text}))

    assert caught.value.errors()[0]["type"] == "binary_needs_base64"


@pytest.mark.parametrize(
    "text, raw", [("", b""), ("//4=", b"\xff\xfe"), ("abcd", b"i\xb7\x1d")]
)
def test_base64_text_is_still_read(text, raw):
    assert Blob(data=text).data == bson.Binary(raw)
