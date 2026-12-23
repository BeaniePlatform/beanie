"""The registry of the keys Beanie stores in a document next to the fields
of the model.

One row per key, named by a member of `StoredKey`: the name stored by default
in 3.0, the name 2.x stored (written when `init_beanie(v2_compatibility=True)`)
and the name of the setting that gives it another name. Init fills the
settings of every document class with the resolved names (`_resolve_key`, the
only caller), so code reads `settings.deleted_key`, `settings.revision_key`
and `settings.class_key` and never writes the literal name. A new key is one
member of the enum and one row of the registry; the test
`tests/odm/test_stored_key_literals.py` keeps the literals out.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import Field
from pydantic.fields import FieldInfo

from beanie._wire import wire


@wire("stored")
class StoredKey(StrEnum):
    """The service keys Beanie stores in the root of a document."""

    CLASS = "class"
    REVISION = "revision"
    DELETED = "deleted"


# the names of the two hidden model fields; the only place
# that spells them
REVISION_FIELD = "beanie_revision_id"
DELETED_FIELD = "beanie_deleted_at"
HIDDEN_FIELDS = frozenset({REVISION_FIELD, DELETED_FIELD})

# what a hidden field looks like: the annotation of each; the
# default is None, `exclude=True`, `repr=False` for both. The one place that
# says it: the injection of the field, `is_hidden_field` and the test that
# the declared field of `Document` agrees all read it.
HIDDEN_ANNOTATIONS: dict[str, Any] = {
    REVISION_FIELD: UUID | None,
    DELETED_FIELD: datetime | None,
}


def hidden_field_info(name: str) -> FieldInfo:
    """The field a hidden field is made of."""
    return FieldInfo.from_annotated_attribute(
        HIDDEN_ANNOTATIONS[name], Field(default=None, exclude=True, repr=False)
    )


@dataclass(frozen=True)
class StoredKeyRow:
    key: StoredKey
    default: str
    v2: str
    setting: str
    # the hidden model field that holds the value
    field: str | None = None


STORED_KEYS: tuple[StoredKeyRow, ...] = (
    StoredKeyRow(StoredKey.CLASS, "_class_id", "_class_id", "class_key"),
    StoredKeyRow(
        StoredKey.REVISION,
        "_revision_id",
        "revision_id",
        "revision_key",
        REVISION_FIELD,
    ),
    StoredKeyRow(
        StoredKey.DELETED,
        "_deleted_at",
        "deleted_at",
        "deleted_key",
        DELETED_FIELD,
    ),
)

_BY_KEY = {row.key: row for row in STORED_KEYS}


def _resolve_key(
    key: StoredKey, declared: str | None, v2_compatibility: bool
) -> str:
    """The stored name of `key`: the one the document declares, else the 2.x
    name when the flag is on, else the default. Called by init only."""
    if declared is not None:
        return declared
    row = _BY_KEY[key]
    return row.v2 if v2_compatibility else row.default


def default_key(key: StoredKey) -> str:
    """The 3.0 default stored name of `key`, for the places that know no
    class (the data service reads raw collections)."""
    return _BY_KEY[key].default
