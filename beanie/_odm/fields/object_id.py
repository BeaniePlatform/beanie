"""Object id field type (module B of the contract).

`BeanieObjectId` is a `bson.ObjectId` that pydantic can validate, dump and
describe. `PydanticObjectId` is the same class under its older name.
"""

import re
from typing import Any

from bson import ObjectId
from pydantic import (
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    ValidatorFunctionWrapHandler,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import core_schema
from pydantic_core.core_schema import CoreSchema

from beanie.exceptions import ObjectIdError

_HEX_TEXT = r"^[0-9a-fA-F]{24}$"
_HEX_24 = re.compile(r"[0-9a-fA-F]{24}")
_EXAMPLE = "5eb7cf5a86d9755df3a6c593"


class BeanieObjectId(ObjectId):
    """An `ObjectId` that is a valid pydantic field type: it takes an
    `ObjectId` or 24 hex digits (as text, or as bytes in Python mode) and is
    dumped as the 24 lower case hex digits in JSON mode."""

    @staticmethod
    def _as_hex_text(value: Any) -> str:
        """The 24 hex digits that `value` spells, or a refusal."""
        text = value
        if isinstance(value, bytes):
            try:
                text = value.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                raise ObjectIdError(
                    "the bytes do not hold UTF-8 text",
                    hint="Pass the bytes of a UTF-8 text with 24 hex digits.",
                ) from None
        if not isinstance(text, str) or _HEX_24.fullmatch(text) is None:
            raise ObjectIdError(
                "expected an ObjectId or exactly 24 hex digits",
                hint="Pass an ObjectId or a text of 24 hex digits.",
            )
        return text

    @classmethod
    def _from_python(cls, value: Any) -> "BeanieObjectId":
        """Turn what Python code hands over into an id, or refuse it."""
        if isinstance(value, ObjectId):
            return cls(value)
        return cls(cls._as_hex_text(value))

    @classmethod
    def _from_json(
        cls, value: Any, handler: ValidatorFunctionWrapHandler
    ) -> "BeanieObjectId":
        """JSON gives an id only as a text of 24 hex digits."""
        if not isinstance(value, str):
            raise ObjectIdError(
                "expected a text of exactly 24 hex digits, got "
                f"{type(value).__name__}",
                hint="Pass a text of 24 hex digits.",
            )
        return cls(cls._as_hex_text(handler(value)))

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        from_json = core_schema.no_info_wrap_validator_function(
            cls._from_json, core_schema.str_schema()
        )
        return core_schema.json_or_python_schema(
            json_schema=from_json,
            python_schema=core_schema.no_info_plain_validator_function(
                cls._from_python
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(
                str, when_used="json"
            ),
            ref=f"{cls.__module__}.{cls.__qualname__}",
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        reference = handler(schema)
        handler.resolve_ref_schema(reference).update(
            {
                "type": "string",
                "minLength": 24,
                "maxLength": 24,
                "pattern": _HEX_TEXT,
                "examples": [_EXAMPLE],
            }
        )
        return reference


PydanticObjectId = BeanieObjectId
