"""Put the stored keys of a document class on its fields.

The model fields are the hidden `beanie_revision_id` and `beanie_deleted_at`
(the names `revision_id` and `deleted_at` are free for the user). The name
written to the database is the alias of the field, and the alias is the
stored key the class resolves (`binding.key_of`).
"""

from copy import copy
from typing import TYPE_CHECKING

from beanie._odm import binding
from beanie._odm.registry import DocsRegistry
from beanie._odm.stored_keys import STORED_KEYS, StoredKey
from beanie._odm.utils.typing import get_model_fields
from beanie.exceptions import InitError

if TYPE_CHECKING:
    from beanie.documents import Document

_FIELD_OF_KEY = {
    row.key: row.field for row in STORED_KEYS if row.field is not None
}


def alias_stored_keys(document_class: "type[Document]") -> None:
    """Give the two hidden fields (`beanie_revision_id`, `beanie_deleted_at`)
    the stored key of the class as their alias. A field that the class gave an
    alias of its own (priority 2) is an error: the class cannot store one
    field under two names."""
    fields = get_model_fields(document_class)
    changed = False
    for stored, field_name in _FIELD_OF_KEY.items():
        field = fields.get(field_name)
        if field is None:
            continue
        key = binding.key_of(document_class, stored)
        own = (
            field.alias or field.validation_alias or field.serialization_alias
        )
        if field.alias_priority == 2 and own != key:
            raise InitError(
                f"{document_class.__name__}.{field_name} has the alias "
                f"'{own}', but its stored key is '{key}'.",
                hint=(
                    "Remove the alias and name the key in Settings."
                    f"{stored.value}_key (or use "
                    "init_beanie(v2_compatibility=True))."
                ),
            )
        if field.alias == key:
            continue
        renamed = copy(field)
        renamed.alias = key
        renamed.validation_alias = key
        renamed.serialization_alias = key
        fields[field_name] = renamed
        changed = True
    if changed:
        # a link that names a class not resolved yet stays unresolved: the
        # init reports it with its own text (the check "not listed")
        DocsRegistry.rebuild_model(document_class)


def check_family_keys(
    document_class: "type[Document]", others: "list[type[Document]]"
) -> None:
    """Classes of one collection store the revision and the deleted mark
    under one name each: the filters and the plan of a class are built from
    its own key, so a sibling with another key would read and write some
    rows under the wrong name."""
    for other in others:
        if other is document_class:
            continue
        for stored, has in (
            (
                StoredKey.REVISION,
                lambda c: c.beanie_model.settings.use_revision,
            ),
            (StoredKey.DELETED, binding.has_soft_delete),
        ):
            if not (has(document_class) and has(other)):
                continue
            mine = binding.key_of(document_class, stored)
            theirs = binding.key_of(other, stored)
            if mine != theirs:
                raise InitError(
                    f"{document_class.__name__} stores the {stored.value} key "
                    f"under '{mine}' and {other.__name__}, in the same "
                    f"collection, under '{theirs}'.",
                    hint=(
                        f"Give every class of the collection the same "
                        f"Settings.{stored.value}_key (or none)."
                    ),
                )
