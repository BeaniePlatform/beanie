# Derived from lazy-model 0.4.0 (https://pypi.org/project/lazy-model/),
# Copyright 2022 Roman Right (Korolev), licensed under the Apache License,
# Version 2.0 (see the LICENSE file of this project).
# Changes: moved into Beanie, the Pydantic v1 parser removed.
"""Pydantic models that parse each field on first access."""

from typing import TYPE_CHECKING, Any

import pydantic_core
from pydantic import BaseModel, PrivateAttr, TypeAdapter, ValidationError
from pydantic._internal import _fields

_object_setattr = object.__setattr__


class NotAnObject:
    """Marker of a field which is not parsed yet."""

    def __repr__(self):
        return "NAO"


NAO = NotAnObject()


# mypy treats the name MYPY as true, other type checkers do not. lazy-model had
# no py.typed, so mypy saw this base class as Any. Keeping it so adds no errors
# to user code; other checkers read the class, as they did before.
MYPY = False
if MYPY:
    LazyModel: Any
else:

    class LazyModel(BaseModel):
        _store: dict[str, Any] = PrivateAttr(default_factory=dict)
        # Saved in pickles by lazy-model and compared by ==, so it has to stay.
        _lazily_parsed: bool = PrivateAttr(default=False)

        @classmethod
        def lazy_parse(
            cls,
            data: dict[str, Any],
            fields: set[str] | None = None,
        ):
            """
            Build a model which keeps the raw data and parses it on demand.

            :param data: raw data, keyed by field aliases
            :param fields: aliases of the fields to parse right away
            """
            fields_values = {}
            field_alias_map = {}
            if fields is None:
                fields = set()
            for name, field in cls.model_fields.items():
                fields_values[name] = NAO
                alias = field.alias or name
                if alias in fields:
                    field_alias_map[alias] = name
            field_set = set(fields_values.keys())
            m = cls.model_construct(field_set, **fields_values)
            m._store = data

            for alias in fields:
                m._set_attr(field_alias_map[alias], data[alias])
            return m

        def _parse_value(self, name, value):
            field_type = self.__class__.model_fields.get(name).annotation
            try:
                value = TypeAdapter(field_type).validate_python(value)
            except ValidationError as e:
                if (
                    value is None
                    and self.__class__.model_fields.get(name).required is False
                ):
                    value = None
                else:
                    raise e
            return value

        def parse_store(self):
            """Parse all the fields which are not parsed yet."""
            for name in self.__class__.model_fields:
                self.__getattribute__(name)

        def _set_attr(self, name: str, value: Any) -> None:
            """
            Set a field value with validation, mirrors
            `pydantic.BaseModel.__setattr__`.
            """
            if name in self.__class_vars__:
                raise AttributeError(
                    f"{name!r} is a ClassVar of `{self.__class__.__name__}` and cannot be set on an instance. "
                    f"If you want to set a value on the class, use `{self.__class__.__name__}.{name} = value`."
                )
            elif not _fields.is_valid_field_name(name):
                if (
                    self.__pydantic_private__ is None
                    or name not in self.__private_attributes__
                ):
                    _object_setattr(self, name, value)
                else:
                    attribute = self.__private_attributes__[name]
                    if hasattr(attribute, "__set__"):
                        attribute.__set__(self, value)  # type: ignore
                    else:
                        self.__pydantic_private__[name] = value
                return
            elif self.model_config.get("frozen", None):
                error: pydantic_core.InitErrorDetails = {
                    "type": "frozen_instance",
                    "loc": (name,),
                    "input": value,
                }
                raise pydantic_core.ValidationError.from_exception_data(
                    self.__class__.__name__, [error]
                )

            attr = getattr(self.__class__, name, None)
            if isinstance(attr, property):
                attr.__set__(self, value)
            self.__pydantic_validator__.validate_assignment(self, name, value)

        if not TYPE_CHECKING:

            def __getattribute__(self, item):
                # If __class__ is accessed, return it directly to avoid recursion
                if item == "__class__":
                    return super().__getattribute__(item)

                # If called on the class itself,
                # delegate to super's __getattribute__
                if type(self) is type:  # Check if self is a class
                    return super(type, self).__getattribute__(item)

                # For instances, use the object's __getattribute__
                # to prevent recursion
                res = object.__getattribute__(self, item)
                if res is NAO:
                    field_info = self.__class__.model_fields.get(item)
                    alias = field_info.alias or item
                    value = self._store.get(alias, NAO)
                    if value is NAO:
                        value = field_info.get_default()
                    else:
                        value = self._parse_value(item, value)
                    self._set_attr(item, value)
                    res = super().__getattribute__(item)
                return res
