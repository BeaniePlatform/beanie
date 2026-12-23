"""The path of Beanie 2 `beanie.odm.fields`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.fields import (
    BackLink,
    BeanieObjectId,
    DeleteRules,
    Indexed,
    IndexModelField,
    Link,
    PydanticObjectId,
    WriteRules,
)

warn_old_module("beanie.odm.fields")

__all__ = [
    "BackLink",
    "BeanieObjectId",
    "DeleteRules",
    "IndexModelField",
    "Indexed",
    "Link",
    "PydanticObjectId",
    "WriteRules",
]
