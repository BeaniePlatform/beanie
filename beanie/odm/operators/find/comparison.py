"""The path of Beanie 2 `beanie.odm.operators.find.comparison`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import (
    GT,
    GTE,
    LT,
    LTE,
    NE,
    Eq,
    In,
    NotIn,
)

warn_old_module("beanie.odm.operators.find.comparison")

__all__ = [
    "Eq",
    "GT",
    "GTE",
    "In",
    "LT",
    "LTE",
    "NE",
    "NotIn",
]
