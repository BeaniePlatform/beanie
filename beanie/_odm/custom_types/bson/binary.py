import base64
from typing import Annotated, Any

import bson
from pydantic import PlainSerializer, PlainValidator, WithJsonSchema
from pydantic_core import PydanticCustomError


def _as_binary(value: Any) -> Any:
    if isinstance(value, bson.Binary):
        return value
    if isinstance(value, bytes | bytearray | memoryview):
        return bson.Binary(value)
    if isinstance(value, str):
        # strict: a character outside the alphabet is an error, it is never
        # left out (the lax decoder of pydantic turned "!!" into b"")
        try:
            decoded = base64.b64decode(value, validate=True)
        except ValueError as error:  # binascii.Error is one
            raise PydanticCustomError(
                "binary_needs_base64",
                "{reason}",
                {
                    "reason": f"Base64 decoding error: {error}. A text for "
                    "a binary field is base64, for example '//4='."
                },
            ) from None
        return bson.Binary(decoded)
    raise PydanticCustomError(
        "binary_needs_bytes",
        "{reason}",
        {
            "reason": (
                "a binary field takes bytes (or a bson.Binary, or base64 "
                f"text), got {type(value).__name__}. Example: b'abc'."
            )
        },
    )


def _as_base64(value: bson.Binary) -> str:
    return base64.b64encode(bytes(value)).decode("ascii")


# A field type for `bson.Binary` values. Plain bytes are accepted and wrapped
# in a `bson.Binary`; a value that already is one is left as it is; a `str` is
# base64 text (the form of JSON). In Python mode a dump keeps the `bson.Binary`;
# in JSON mode it is written as base64 text, and the JSON schema is a string
# with the format "base64".
BsonBinary = Annotated[
    bson.Binary,
    PlainValidator(_as_binary),
    PlainSerializer(_as_base64, return_type=str, when_used="json"),
    WithJsonSchema({"type": "string", "format": "base64"}),
]
