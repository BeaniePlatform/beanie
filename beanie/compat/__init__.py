"""`beanie.compat`: the compatibility of stored data between 2.x and 3.0.

2.x stored the revision of a document under `revision_id` and the soft delete
mark under `deleted_at`; 3.0 stores them under `_revision_id` and
`_deleted_at` (or under the names of the settings `revision_key` and
`deleted_key`, or under the 2.x names when `v2_compatibility` is on). The
data is not checked when `init_beanie` runs; this module does it:

- `scan(database, models)` counts, per collection and key, the rows under the
  old name, the rows under the new name and the rows that have both. It reads
  only.
- `rename(database, models)` moves the keys with `$rename` on the raw
  collection (the models cannot read the old key any more). It is idempotent:
  its filter takes only the rows that still have the old key, so a run that
  stopped half way is finished by the next one. `reverse=True` moves the keys
  back to the 2.x names. It writes only with `dry_run=False`.

The models are the classes of the project; they need not be set up by
`init_beanie`. The target names come from their `Settings` (`deleted_key`,
`revision_key`) and from `v2_compatibility`.
"""

from __future__ import annotations

from beanie.compat._rename import RenameResult, rename
from beanie.compat._scan import (
    CollectionReport,
    CompatReport,
    KeyReport,
    scan,
)

__all__ = [
    "CollectionReport",
    "CompatReport",
    "KeyReport",
    "RenameResult",
    "rename",
    "scan",
]


# The names of this package are defined in its private submodules (the files
# stay small); they count as public by the package path, so `__module__` is
# the package, as in Pydantic. A test checks that each of these names is
# defined in a file of this package.
def _publish() -> None:
    namespace = globals()
    for name in __all__:
        value = namespace[name]
        if getattr(value, "__module__", "").startswith(__name__ + "._"):
            value.__module__ = __name__


_publish()
del _publish
