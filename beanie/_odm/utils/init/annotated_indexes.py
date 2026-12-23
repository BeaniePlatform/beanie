"""
Vector indexes declared in field annotations (`Vector`, `VectorFilter`),
merged into `Settings.search_indexes` when a Document class is initialized.
"""

import typing
from typing import TYPE_CHECKING, Any

from pydantic import Field
from pydantic.fields import FieldInfo

from beanie._odm import binding
from beanie._odm.fields.vector import (
    AutoEmbedIndex,
    Embedded,
    Vector,
    VectorFilter,
    VectorIndex,
)
from beanie._odm.registry import DocsRegistry
from beanie._odm.stored_keys import DELETED_FIELD, StoredKey, hidden_field_info
from beanie._odm.utils.typing import get_model_fields, unwrap_optional
from beanie.exceptions import ModelError

if TYPE_CHECKING:
    from beanie.documents import Document


def _is_list_of_floats(annotation: Any) -> bool:
    inner = unwrap_optional(annotation)
    if inner is not None:
        annotation = inner
    return typing.get_origin(annotation) is list and typing.get_args(
        annotation
    ) in ((float,), (int,))


GENERATED = "embedded_generated"


def _is_str(annotation: Any) -> bool:
    inner = unwrap_optional(annotation)
    return (annotation if inner is None else inner) is str


def inject_embedded_fields(document_class: type["Document"]) -> None:
    """
    Add the vector and hash fields that `Embedded` fields generate. A field
    that was generated before (the class inherits it from a parent that was
    initialized earlier) is left alone; any other field of the same name is
    an error.
    """
    fields = get_model_fields(document_class)
    added = False
    for name, info in list(fields.items()):
        for marker in info.metadata:
            if not isinstance(marker, Embedded):
                continue
            if not _is_str(info.annotation):
                raise ModelError(
                    f"{document_class.__name__}.{name}: Embedded() goes on "
                    "a str field",
                    hint="Put Embedded() on a field whose type is str.",
                )
            generated: list[tuple[str, Any, bool]] = [
                (marker.vector_name(name), list[float] | None, False),
                (marker.hash_name(name), str | None, True),
            ]
            for field_name, annotation, show in generated:
                existing = fields.get(field_name)
                if existing is not None:
                    extra = existing.json_schema_extra
                    if isinstance(extra, dict) and extra.get(GENERATED):
                        continue
                    raise ModelError(
                        f"{document_class.__name__}: Embedded() on '{name}' "
                        f"generates the field '{field_name}', which the "
                        "model already declares; rename one of them with "
                        "vector_field= / hash_field=",
                        hint="Rename the field of the model, or set vector_field= / hash_field= on Embedded().",
                    )
                fields[field_name] = FieldInfo.from_annotated_attribute(
                    annotation,
                    Field(
                        default=None,
                        repr=show,
                        json_schema_extra={GENERATED: True},
                    ),
                )
                added = True
    if added:
        # a link that names a class not resolved yet stays unresolved: the
        # init reports it with its own text (the check "not listed")
        DocsRegistry.rebuild_model(document_class)


def _annotated_indexes(
    document_class: type["Document"],
) -> tuple[list[VectorIndex], list[tuple[str, str | None]]]:
    """The indexes declared by `Vector` annotations, and the
    `(field, index name or None)` pairs declared by `VectorFilter`."""
    indexes: list[VectorIndex] = []
    filters: list[tuple[str, str | None]] = []
    for name, info in get_model_fields(document_class).items():
        key = info.alias or name
        for marker in info.metadata:
            if isinstance(marker, Vector):
                if not _is_list_of_floats(info.annotation):
                    raise ModelError(
                        f"{document_class.__name__}.{name}: Vector() goes on "
                        "a list[float] field",
                        hint="Put Vector() on a field whose type is list[float].",
                    )
                indexes.append(marker.build_index(key))
            elif isinstance(marker, Embedded):
                indexes.append(marker.build_index(key))
            elif isinstance(marker, VectorFilter):
                filters.append((key, marker.index))
    return indexes, filters


def _with_filters(
    index: VectorIndex | AutoEmbedIndex, extra: list[str]
) -> VectorIndex | AutoEmbedIndex:
    added = [path for path in extra if path not in index.filters]
    if not added:
        return index
    return index.model_copy(update={"filters": [*index.filters, *added]})


def inject_soft_delete_field(document_class: type["Document"]) -> None:
    """
    Give a class that uses soft delete (`Settings.use_soft_delete`) the field
    `beanie_deleted_at`: `None` for a live document, the time of the delete for a
    marked one. A class that declares the field itself keeps its own; a
    class without the setting gets nothing.
    """
    if not binding.has_soft_delete(document_class):
        return
    fields = get_model_fields(document_class)
    if DELETED_FIELD in fields:
        return
    fields[DELETED_FIELD] = hidden_field_info(DELETED_FIELD)
    # a link that names a class not resolved yet stays unresolved (see above)
    DocsRegistry.rebuild_model(document_class)


def set_effective_search_indexes(document_class: type["Document"]) -> None:
    """
    Make the declared `Settings.search_indexes` of the class the effective
    ones: the one place that computes them, read by `Model.search_indexes()`
    and by the index creation. Add the indexes declared by `Vector`
    annotations, add every `VectorFilter` field to the filters of the vector
    indexes it names (all of them without a name), and add the deleted mark
    to the filters of every vector index of a soft delete model (every read
    of such a model filters on the mark, and Atlas filters a vector search
    only on the fields its index lists). The mark is the stored key of the
    class (`_deleted_at`, `deleted_at` under `v2_compatibility`, or
    `Settings.deleted_key`); a filter written by hand stays as written.

    The same name declared in an annotation and in Settings must have the
    same definition, and is then one index; a different definition raises
    `ModelError`. The declaration in Settings is never changed in place.
    """
    indexes, filters = _annotated_indexes(document_class)
    if binding.has_soft_delete(document_class):
        filters.append(
            (binding.key_of(document_class, StoredKey.DELETED), None)
        )
    settings = document_class.beanie_model.settings
    merged = list(settings.search_indexes)
    declared = {index.name: index for index in merged}
    for annotated in indexes:
        existing = declared.get(annotated.name)
        if existing is None:
            merged.append(annotated)
            declared[annotated.name] = annotated
        elif existing != annotated:
            raise ModelError(
                f"{document_class.__name__}: the index '{annotated.name}' is "
                "declared in a Vector annotation and in "
                "Settings.search_indexes with different definitions",
                hint="Declare the index in one place only, or make both definitions equal.",
            )
    vector_names = {
        index.name
        for index in merged
        if isinstance(index, (VectorIndex, AutoEmbedIndex))
    }
    for _, wanted in filters:
        if wanted is not None and wanted not in vector_names:
            raise ModelError(
                f"{document_class.__name__}: VectorFilter(index='{wanted}') "
                "names no vector index",
                hint="Use the name of a vector index declared on the model, or remove the index= argument.",
            )
    result: list[Any] = []
    for entry in merged:
        if isinstance(entry, (VectorIndex, AutoEmbedIndex)):
            entry = _with_filters(
                entry,
                [
                    key
                    for key, wanted in filters
                    if wanted is None or wanted == entry.name
                ],
            )
        result.append(entry)
    settings.search_indexes = result
