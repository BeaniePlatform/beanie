"""The path of Beanie 2 `beanie.odm.operators.update.general`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie.operators import (
    CurrentDate,
    Inc,
    Max,
    Min,
    Mul,
    Rename,
    Set,
    SetOnInsert,
    Unset,
)

warn_old_module("beanie.odm.operators.update.general")

__all__ = [
    "CurrentDate",
    "Inc",
    "Max",
    "Min",
    "Mul",
    "Rename",
    "Set",
    "SetOnInsert",
    "Unset",
]
