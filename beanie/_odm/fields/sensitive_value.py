"""The wrapper type `Sensitive[T]`.

    class User(Document):
        email: Sensitive[str]

    user.email            # a Sensitive object: repr, str and JSON show the mask
    user.email.reveal()   # the real value, the only way to get it

The value is held inside the object. The type is visible in the annotation,
like pydantic `Secret[T]`: `Sensitive[T]` is one plain generic class, the
field checks the value as `T` and the constructor checks nothing but the mask.
Nothing is hidden in a serializer of the model: `model_dump()` gives the
wrapper, the JSON dumps give the mask text, also for a wrapper in an `Any`
field. The mask is refused as an input, so a masked dump that is
validated again fails loudly instead of storing the mask over a secret.

Design invariants: the mechanism is one generic class with its own
pydantic schema and the plain protocol methods `__repr__`, `__str__`,
`__eq__`. A reader of the call site sees the type and the call `.reveal()`.
`model_dump` and `model_dump_json` are plain pydantic; the type has a
documented schema of its own, as `SecretStr` has.

The error of a Sensitive field has no value: validation errors are emitted with
the mask text `"[redacted]"` as `input` and only the kinds of the inner errors
leave this schema (the protection works at the level of the field).

Limits, said in the docs: a native query or pipeline does not know the type
and a plain value in an `Any` field is not marked.
"""

from collections.abc import Mapping
from typing import Any, ClassVar, Generic, TypeVar, get_args, get_origin

from pydantic import (
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    ValidationError,
)
from pydantic_core import (
    InitErrorDetails,
    PydanticCustomError,
    SchemaSerializer,
    core_schema,
)

from beanie._odm.fields.stored_context import is_stored_row
from beanie.exceptions import UsageError

T = TypeVar("T")

MASK = "[redacted]"


def _holds_mask(value: Any) -> bool:
    """Whether the text of the mask is in `value` (a container is looked
    into).
    """
    if isinstance(value, str):
        return value == MASK
    if isinstance(value, Mapping):
        return any(_holds_mask(item) for item in value.values())
    if isinstance(value, list | tuple | set | frozenset):
        return any(_holds_mask(item) for item in value)
    return False


def is_sensitive(annotation: Any) -> bool:
    """Whether an annotation is `Sensitive` or `Sensitive[T]`."""
    origin = get_origin(annotation) or annotation
    return isinstance(origin, type) and issubclass(origin, Sensitive)


def inner_type(annotation: Any) -> Any:
    """The type in `Sensitive[T]`: `T` (Any for the bare class)."""
    args = get_args(annotation)
    if args:
        return args[0]
    if isinstance(annotation, type):
        # `class Token(Sensitive[str])`: the argument of the base
        for klass in annotation.__mro__:
            for base in vars(klass).get("__orig_bases__", ()):
                found = get_args(base)
                origin = get_origin(base)
                if (
                    found
                    and isinstance(origin, type)
                    and issubclass(origin, Sensitive)
                ):
                    return found[0]
    return Any


def _stored(info: core_schema.ValidationInfo) -> bool:
    return is_stored_row(info.context)


def _rebuild(cls: "type[Sensitive[Any]]", value: Any) -> "Sensitive[Any]":
    """Make the wrapper again for pickle and copy (the value is trusted); a
    subclass such as `class Token(Sensitive[str])` stays that subclass."""
    return cls._make(value)


# the metadata key of the validator of a Sensitive field
SENSITIVE_WRAP = "beanie_sensitive_wrap"
SENSITIVE_INNER = "beanie_sensitive_inner"


def _dump(value: Any, info: core_schema.SerializationInfo) -> Any:
    """The JSON dumps give the mask, the python dump gives the wrapper."""
    return MASK if info.mode_is_json() else value


# What pydantic uses for a value whose field type does not name it: a field of
# type `Any` or `object`, a plain `dict` or `list`. pydantic looks for
# `__pydantic_serializer__` on the class of such a value, as it does for a
# model, so the wrapper is masked there too and a dump never fails or leaks.
_ANY_SERIALIZER = SchemaSerializer(
    core_schema.any_schema(
        serialization=core_schema.plain_serializer_function_ser_schema(
            _dump, info_arg=True, when_used="always"
        )
    )
)


class Sensitive(Generic[T]):
    """A value that shows itself only through `.reveal()`.

    A field `Sensitive[str]` checks the value as a `str` when the model is
    filled; the constructor `Sensitive(x)` takes any value (it refuses only
    the text of the mask). It is equal to a plain value of the same content, and it
    is not hashable. It has no length, no iteration and no `bool` of its own,
    so nothing about the content is told by accident.
    """

    __slots__ = ("_value",)

    _value: T
    __pydantic_serializer__: ClassVar[SchemaSerializer] = _ANY_SERIALIZER

    @classmethod
    def _make(cls, value: Any) -> "Sensitive[Any]":
        made = object.__new__(cls)
        object.__setattr__(made, "_value", value)
        return made

    def __init__(self, value: "T | Sensitive[T]") -> None:
        if isinstance(value, Sensitive):
            value = value._value
        if _holds_mask(value):
            raise UsageError(
                "the text of the mask is not a value: to copy data use "
                "the real values (.reveal())",
                hint="Use .reveal() to get the real value before you copy it.",
            )
        object.__setattr__(self, "_value", value)

    def reveal(self) -> T:
        """The real value."""
        return self._value

    def __repr__(self) -> str:
        return f"{type(self).__name__}({MASK!r})"

    def __str__(self) -> str:
        return MASK

    def __format__(self, spec: str) -> str:
        return format(MASK, spec)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Sensitive):
            other = other._value
        return bool(self._value == other)

    # No `__hash__`: a class that defines `__eq__` is unhashable in Python,
    # and `hash()` raises the standard TypeError. A hash of the real value
    # would leak it.

    def __reduce__(self) -> tuple[Any, ...]:
        return (_rebuild, (type(self), self._value))

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "__orig_class__":
            # `Sensitive[str](x)` makes typing set this on the new object; the
            # AttributeError is what typing expects of a class that refuses
            raise AttributeError(name)
        raise UsageError(
            "a Sensitive value cannot be changed",
            hint="Make a new value with Sensitive(...) and assign that to the field.",
        )

    def __delattr__(self, name: str) -> None:
        raise UsageError(
            "a Sensitive value cannot be changed",
            hint="Make a new value with Sensitive(...) and assign that to the field.",
        )

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source: Any,
        handler: GetCoreSchemaHandler,
    ) -> core_schema.WrapValidatorFunctionSchema:
        inner = inner_type(source)
        inner_schema = (
            core_schema.any_schema()
            if inner is Any
            else handler.generate_schema(inner)
        )

        def validate(
            value: Any,
            step: core_schema.ValidatorFunctionWrapHandler,
            info: core_schema.ValidationInfo,
        ) -> Any:
            if isinstance(value, Sensitive):
                value = value._value
            if _holds_mask(value) and not _stored(info):
                raise ValidationError.from_exception_data(
                    cls.__name__,
                    [
                        InitErrorDetails(
                            type=PydanticCustomError(
                                "sensitive_mask",
                                "the text of the mask is not a value for a "
                                "Sensitive field: to copy data use the real "
                                "values (.reveal())",
                            ),
                            input=MASK,
                        )
                    ],
                )
            try:
                return cls._make(step(value))
            except ValidationError as error:
                # pydantic puts the input of a field into every error of the
                # field: emit a redacted plain string as input and only the
                # kinds of the inner errors
                raise ValidationError.from_exception_data(
                    cls.__name__,
                    [
                        InitErrorDetails(
                            type=PydanticCustomError(
                                "sensitive_invalid",
                                "not a valid value ({kinds})",
                                {
                                    "kinds": ", ".join(
                                        str(entry["type"])
                                        for entry in error.errors(
                                            include_input=False
                                        )
                                    )
                                },
                            ),
                            input=MASK,
                        )
                    ],
                ) from None

        return core_schema.with_info_wrap_validator_function(
            validate,
            inner_schema,
            # the reader of stored Decimal128 values looks through this
            # wrapper: it only hands the value to the type inside
            metadata={SENSITIVE_WRAP: True, SENSITIVE_INNER: inner_schema},
            serialization=core_schema.plain_serializer_function_ser_schema(
                _dump,
                info_arg=True,
                when_used="always",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        schema: core_schema.CoreSchema,
        handler: GetJsonSchemaHandler,
    ) -> dict[str, Any]:
        if handler.mode == "validation":
            # what a client may send: the inner type, never read back
            inner = (schema.get("metadata") or {}).get(SENSITIVE_INNER)
            if inner is not None:
                return {**handler(inner), "writeOnly": True}
        return {"type": "string", "format": "password", "writeOnly": True}


__all__ = ["MASK", "SENSITIVE_INNER", "SENSITIVE_WRAP", "Sensitive"]
