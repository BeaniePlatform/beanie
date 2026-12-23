"""The path of Beanie 2 `beanie.odm.operators.find.evaluation`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import (
    Expr,
    JsonSchema,
    Mod,
    RegEx,
    Text,
)

warn_old_module("beanie.odm.operators.find.evaluation")

__all__ = [
    "Expr",
    "JsonSchema",
    "Mod",
    "RegEx",
    "Text",
]
