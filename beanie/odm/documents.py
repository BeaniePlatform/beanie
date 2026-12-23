"""The path of Beanie 2 `beanie.odm.documents`.

It still works and warns. Use the new import named in the warning.
"""

from beanie import Document
from beanie._deprecation import warn_old_module
from beanie.documents import MergeStrategy

warn_old_module("beanie.odm.documents")

__all__ = [
    "Document",
    "MergeStrategy",
]
