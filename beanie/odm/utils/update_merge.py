"""The path of Beanie 2 `beanie.odm.utils.update_merge`.

It still works and warns. Use the new import named in the warning.
"""

from beanie._deprecation import warn_old_module
from beanie._moved import old_names
from beanie.exceptions import MergeConflictError

warn_old_module("beanie.odm.utils.update_merge")

# a name that Beanie 2 had here and 3 removed (ActionConflictResolution) is
# a RemovedNameError with its reason, not a bare ImportError
__getattr__ = old_names(__name__)

__all__ = [
    "MergeConflictError",
]
