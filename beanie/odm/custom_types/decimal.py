"""The path of Beanie 2 `beanie.odm.custom_types.decimal`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.fields import DecimalAnnotation

warn_old_module("beanie.odm.custom_types.decimal")

__all__ = [
    "DecimalAnnotation",
]
