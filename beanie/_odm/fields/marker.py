"""The base of the markers a user puts in `Annotated` (`FileRule`, `Vector`,
`Embedded`, `VectorFilter`): frozen pydantic models that refuse unknown
arguments (any class the user constructs is a pydantic model).

A pydantic model in `Annotated` would replace the schema of the field by its
own. `__get_pydantic_core_schema__` leaves the schema of the
field alone; for the marker's own class it stays the model's schema, so the
marker can still be validated by itself.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, GetCoreSchemaHandler
from pydantic_core import CoreSchema


class Marker(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return handler(source)
