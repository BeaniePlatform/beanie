"""The path of Beanie 2 `beanie.odm.utils.init`.

It still works and warns. Use the new import named in the warning.
"""

from beanie import init_beanie
from beanie._deprecation import warn_old_module

warn_old_module("beanie.odm.utils.init")

__all__ = [
    "init_beanie",
]
