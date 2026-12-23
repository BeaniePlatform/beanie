"""
Client-side embedding on write: for a `VectorIndex` that declares a
`source` text field and an `embedder`, fill the vector field from the text
before the document is written.

`source` and the index `path` are paths of stored keys, dotted for nested
fields (`"meta.title"`), through models and dicts (not through lists). The
first segment may be the field's Python name or its alias.
"""

import hashlib
import warnings
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from pymongo import UpdateOne

from beanie._odm.actions import (
    ActionDirections,
    ActionRegistry,
    Before,
    EventTypes,
)
from beanie._odm.fields.vector import EmbeddingProvider, VectorIndex
from beanie._odm.row_gateway import RowGateway
from beanie._odm.utils.typing import (
    get_model_fields,
    get_path,
    set_path,
    stored_path,
)
from beanie.exceptions import (
    EmbeddingDimensionError,
    SearchDefinitionError,
    StaleEmbeddingWarning,
    StateError,
    UsageError,
)

if TYPE_CHECKING:
    from beanie.documents import Document

_UPDATE_EVENTS = [
    EventTypes.REPLACE,
    EventTypes.SAVE,
    EventTypes.SAVE_CHANGES,
]


def source_fingerprint(prepared_text: str, on_overflow: str | None) -> str:
    """Hash of what goes into the embedder: the text as the index
    prepares it (`VectorIndex.prepare_text`) and the `on_overflow`
    setting. 16 hex characters of sha256."""
    data = f"{on_overflow or 'none'}|{prepared_text}".encode()
    return hashlib.sha256(data).hexdigest()[:16]


def _current_fingerprint(document: "Document", index: VectorIndex) -> str:
    return source_fingerprint(
        index.prepare_text(get_path(document, source_of(index))),
        index.on_overflow,
    )


def source_of(index: VectorIndex) -> str:
    """The source path of an index that embeds: `VectorIndex` refuses a
    source without an embedder and the other way round (at its creation),
    and `embedding_indexes` keeps only the indexes that have an embedder."""
    if index.source is None:
        raise StateError(
            f"the index '{index.name}' has no source field",
            hint="This is a bug in Beanie: report it.",
        )
    return index.source


def paths_overlap(a: str, b: str) -> bool:
    """Whether dotted paths `a` and `b` are equal or one contains the other."""
    return a == b or a.startswith(f"{b}.") or b.startswith(f"{a}.")


def embedding_indexes(document_class: type["Document"]) -> list[VectorIndex]:
    return [
        index
        for index in document_class.beanie_model.settings.search_indexes
        if isinstance(index, VectorIndex) and index.embedder is not None
    ]


def check_embedding_indexes(document_class: type["Document"]) -> None:
    """Fail at init if the first segment of an index's source or vector
    path is not a field of the model."""
    fields = get_model_fields(document_class)
    known = set(fields) | {
        info.alias for info in fields.values() if info.alias
    }
    for index in embedding_indexes(document_class):
        checked = [("source", source_of(index)), ("path", index.path)]
        if index.fingerprint is not None:
            checked.append(("fingerprint", index.fingerprint))
        for label, path in checked:
            if path.split(".")[0] not in known:
                raise SearchDefinitionError(
                    f"{document_class.__name__}: VectorIndex "
                    f"'{index.name}' has {label}='{path}', which does not "
                    "start with a field of the model",
                    hint="Start the path with the name of a field of the model.",
                )


def _text_changed_not_vector(document: "Document", index: VectorIndex) -> bool:
    """Whether the baseline shows a changed text and an unchanged vector.
    Without a baseline (state management off, or a document built by hand)
    nothing is known and the answer is no."""
    changed = document.beanie_state._differing((source_of(index), index.path))
    if changed is None:
        return False
    return source_of(index) in changed and index.path not in changed


def _has_no_text(document: "Document", index: VectorIndex) -> bool:
    text = get_path(document, source_of(index))
    return not isinstance(text, str) or not text.strip()


def _needs_clearing(
    document: "Document",
    index: VectorIndex,
    force: bool,
    by_fingerprint: bool = False,
) -> bool:
    """Whether the text is empty but the stored vector still describes a
    text that was there: then the vector and the fingerprint become None. A row
    that was empty from the start is not touched. The baseline decides when
    there is one: the text changed in this write and the vector did not (a
    vector written with the text stays). Without a baseline a stored
    fingerprint shows that the vector came from a text. The manual `reembed`
    tools (`force`) make the vectors match the texts: a row with no text and a
    vector gets None; `reembed_stale` (`by_fingerprint`) does it for a row
    whose stored fingerprint describes a text that is not there."""
    if not _has_no_text(document, index):
        return False
    vector = get_path(document, index.path)
    stored = (
        get_path(document, index.fingerprint)
        if index.fingerprint is not None
        else None
    )
    if vector is None and stored is None:
        return False
    if force or (by_fingerprint and stored is not None):
        return True
    if document.beanie_state._differing((index.path,)) is not None:
        return _text_changed_not_vector(document, index)
    return stored is not None


def _needs_embedding(
    document: "Document", index: VectorIndex, force: bool
) -> bool:
    text = get_path(document, source_of(index))
    if not isinstance(text, str) or not text.strip():
        return False
    if force:
        return True
    if get_path(document, index.path) is None:
        return True
    if index.fingerprint is not None:
        stored = get_path(document, index.fingerprint)
        if stored is None:
            # Written before the fingerprint was turned on: trust the
            # vector, and record what it is now taken to describe. When the
            # baseline shows that the text changed in this save and the
            # vector did not, the vector describes the old text.
            if _text_changed_not_vector(document, index):
                return True
            set_path(
                document,
                index.fingerprint,
                _current_fingerprint(document, index),
            )
            return False
        return stored != _current_fingerprint(document, index)
    # A vector is already there. It is stale only if the text changed and
    # the vector did not (a user who sets both knows what they want). That
    # needs a baseline to compare against, which is the state-management
    # snapshot. Without a baseline (state management off, or a document
    # built by hand) an existing vector is left alone.
    return _text_changed_not_vector(document, index)


async def embed_pending(
    documents: Sequence["Document"],
    *,
    force: bool = False,
    clear_empty: bool = True,
) -> None:
    """
    Embed, in one provider call per class and index, the text of every
    document in `documents` whose vector is missing or stale. Classes that
    turned `auto_embed` off are left alone. With `force` (the manual tools)
    every document with text is embedded, whatever `auto_embed` says.
    """
    by_class: dict[type[Document], list[Document]] = {}
    for document in documents:
        by_class.setdefault(type(document), []).append(document)
    for document_class, group in by_class.items():
        if force or document_class.beanie_model.settings.auto_embed:
            await _embed_group(document_class, group, force, clear_empty)


async def _embed_group(
    document_class: type["Document"],
    documents: Sequence["Document"],
    force: bool,
    clear_empty: bool = True,
    by_fingerprint: bool = False,
    indexes: Sequence[VectorIndex] | None = None,
) -> None:
    """Embed (or clear) the vectors of `documents`, for the `indexes` given
    or else for every index of the class that embeds."""
    for index in (
        embedding_indexes(document_class) if indexes is None else indexes
    ):
        embedder = cast(EmbeddingProvider, index.embedder)
        for document in documents:
            if clear_empty and _needs_clearing(
                document, index, force, by_fingerprint
            ):
                set_path(document, index.path, None)
                if index.fingerprint is not None:
                    set_path(document, index.fingerprint, None)
        pending = [
            document
            for document in documents
            if _needs_embedding(document, index, force)
        ]
        if not pending:
            continue
        result = await embedder.embed_documents(
            [
                index.prepare_text(get_path(document, source_of(index)))
                for document in pending
            ],
            settings=index.provider_settings(),
        )
        vectors = list(result.embeddings)
        if len(vectors) != len(pending):
            raise EmbeddingDimensionError(
                f"{document_class.__name__}: the embedder returned "
                f"{len(vectors)} vectors for {len(pending)} texts",
                hint="Check that the embedder returns one vector for each text it was given.",
            )
        for document, vector in zip(pending, vectors, strict=True):
            if len(vector) != index.dimensions:
                raise EmbeddingDimensionError(
                    f"{document_class.__name__}: the embedder returned a "
                    f"vector of {len(vector)} dimensions but VectorIndex "
                    f"'{index.name}' declares {index.dimensions}",
                    hint="Make the dimensions of the VectorIndex equal to the size of the vectors of the embedder.",
                )
            _put(
                document_class,
                document,
                index,
                index.path,
                [float(x) for x in vector],
            )
            if index.fingerprint is not None:
                _put(
                    document_class,
                    document,
                    index,
                    index.fingerprint,
                    _current_fingerprint(document, index),
                )


def _put(
    document_class: type["Document"],
    document: "Document",
    index: VectorIndex,
    path: str,
    value: Any,
) -> None:
    """Write a value the embedder made. A path whose place is not there (a
    nested model that is None on the way) is an error: the paid vector would
    be lost without a word."""
    if not set_path(document, path, value):
        raise SearchDefinitionError(
            f"{document_class.__name__}: VectorIndex '{index.name}' has "
            f"nowhere to write '{path}': a part of the path is empty on this "
            "document",
            hint="Give the nested model a value before the document is "
            "saved, or use a path that always exists.",
        )


def _require_embedding_indexes(
    document_class: type["Document"],
) -> list[VectorIndex]:
    indexes = embedding_indexes(document_class)
    if not indexes:
        raise SearchDefinitionError(
            f"{document_class.__name__} has no VectorIndex with a source "
            "and an embedder to embed from",
            hint="Declare a VectorIndex with a source field and an embedder in Settings.search_indexes.",
        )
    return indexes


async def embed_document(document: "Document") -> None:
    """Manual tool behind `Document.embed()`."""
    _require_embedding_indexes(type(document))
    await embed_pending([document], force=True, clear_empty=False)


async def _reembed_batch(
    document_class: type["Document"],
    documents: Sequence["Document"],
    indexes: Sequence[VectorIndex],
    session: Any,
) -> int:
    # rows with no text that still hold a vector: it is cleared, and written
    clearing = {
        (document.id, index.name)
        for document in documents
        for index in indexes
        if _needs_clearing(document, index, True)
    }
    # the texts as they are when the provider is asked
    texts = [_texts_of(document, indexes) for document in documents]
    await embed_pending(documents, force=True)
    operations = []
    for document, wanted in zip(documents, texts, strict=True):
        values = {}
        for index in indexes:
            if (
                _has_no_text(document, index)
                and (
                    document.id,
                    index.name,
                )
                not in clearing
            ):
                continue
            paths = [index.path]
            if index.fingerprint is not None:
                paths.append(index.fingerprint)
            for path in paths:
                values[stored_path(document_class, path)] = get_path(
                    document, path
                )
        if values:
            operations.append(_guarded(document, wanted, values))
    return await _write(document_class, operations, session)


def _texts_of(
    document: "Document", indexes: Sequence[VectorIndex]
) -> dict[str, Any]:
    """The text each index of the document embeds, by stored key, as it is
    when the provider is asked."""
    return {
        stored_path(type(document), source_of(index)): get_path(
            document, source_of(index)
        )
        for index in indexes
    }


def _guarded(
    document: "Document",
    texts: Mapping[str, Any],
    values: Mapping[str, Any],
) -> UpdateOne:
    """The write of vectors for one row, only while the row still holds the
    texts that were embedded: a text changed during the (slow) provider call
    keeps its row without the old vector."""
    return UpdateOne({"_id": document.id, **texts}, {"$set": dict(values)})


async def _write(
    document_class: type["Document"],
    operations: Sequence[UpdateOne],
    session: Any,
) -> int:
    """Run the guarded writes; the answer is the number of rows really
    changed (a row deleted or edited meanwhile is not counted)."""
    if not operations:
        return 0
    result = await RowGateway(document_class).bulk(operations, session=session)
    return int(result.matched_count)


def _check_batch_size(batch_size: Any) -> None:
    if (
        isinstance(batch_size, bool)
        or not isinstance(batch_size, int)
        or batch_size < 1
    ):
        raise UsageError(
            f"batch_size must be a positive integer, got {batch_size!r}",
            hint="Pass batch_size >= 1, for example `batch_size=100`.",
        )


async def reembed(
    document_class: type["Document"],
    conditions: Sequence[Any],
    batch_size: int,
    session: Any,
) -> int:
    """Manual tool behind `Document.reembed()`."""
    _check_batch_size(batch_size)
    indexes = _require_embedding_indexes(document_class)
    count = 0
    batch: list[Document] = []
    async for document in document_class.find(*conditions, session=session):
        batch.append(document)
        if len(batch) >= batch_size:
            count += await _reembed_batch(
                document_class, batch, indexes, session
            )
            batch = []
    if batch:
        count += await _reembed_batch(document_class, batch, indexes, session)
    return count


async def reembed_stale(
    document_class: type["Document"],
    conditions: Sequence[Any],
    batch_size: int,
    session: Any,
) -> int:
    """Manual tool behind `Document.reembed_stale()`: embed only the
    documents whose stored fingerprint differs from the hash of their
    text, and record the hash on those that had none."""
    _check_batch_size(batch_size)
    indexes = [
        index
        for index in _require_embedding_indexes(document_class)
        if index.fingerprint is not None
    ]
    if not indexes:
        raise SearchDefinitionError(
            f"{document_class.__name__} has no VectorIndex with a "
            "fingerprint, so stale vectors cannot be told from fresh ones; "
            "use reembed() instead",
            hint="Give the VectorIndex a fingerprint, or call reembed() instead.",
        )
    count = 0
    batch: list[Document] = []
    async for document in document_class.find(*conditions, session=session):
        batch.append(document)
        if len(batch) >= batch_size:
            count += await _reembed_stale_batch(
                document_class, batch, indexes, session
            )
            batch = []
    if batch:
        count += await _reembed_stale_batch(
            document_class, batch, indexes, session
        )
    return count


def _vector_state(
    document: "Document", indexes: Sequence[VectorIndex]
) -> list[Any]:
    return [
        (
            get_path(document, index.path),
            get_path(document, index.fingerprint or index.path),
        )
        for index in indexes
    ]


async def _reembed_stale_batch(
    document_class: type["Document"],
    documents: Sequence["Document"],
    indexes: Sequence[VectorIndex],
    session: Any,
) -> int:
    before = [_vector_state(document, indexes) for document in documents]
    texts = [_texts_of(document, indexes) for document in documents]
    await _embed_group(
        document_class,
        documents,
        False,
        by_fingerprint=True,
        indexes=indexes,
    )
    operations = []
    for document, state, wanted in zip(documents, before, texts, strict=True):
        if _vector_state(document, indexes) == state:
            continue
        values = {}
        for index in indexes:
            for path in (index.path, index.fingerprint):
                if path is not None:
                    values[stored_path(document_class, path)] = get_path(
                        document, path
                    )
        operations.append(_guarded(document, wanted, values))
    return await _write(document_class, operations, session)


def _update_fields(update_query: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """Every `(path, value)` pair an update's operators address."""
    return [
        (path, value)
        for operator, fields in update_query.items()
        if operator.startswith("$") and isinstance(fields, Mapping)
        for path, value in fields.items()
    ]


def _may_change(update_query: Mapping[str, Any], key: str) -> bool:
    """Whether the update can change the value at `key`: it addresses
    `key` itself, something inside it, or an object that contains it."""
    return any(
        paths_overlap(path, key) for path, _ in _update_fields(update_query)
    )


def _writes(update_query: Mapping[str, Any], key: str) -> bool:
    """Whether the update writes a value at `key`: it addresses `key` or
    something inside it, or sets an object that has `key` inside it."""
    for path, value in _update_fields(update_query):
        if path == key or path.startswith(f"{key}."):
            return True
        if (
            key.startswith(f"{path}.")
            and isinstance(value, Mapping)
            and get_path(dict(value), key[len(path) + 1 :]) is not None
        ):
            return True
    return False


def warn_if_embedding_goes_stale(
    document_class: type["Document"], update_query: Any
) -> None:
    """
    Warn when an update changes an embedding source field but not its
    vector in the same operation. Updates built from operators
    (`.update(Set(...))`, `set()`, `inc()`, ...) never load the document,
    so Beanie cannot embed the new text and the stored vector goes stale.
    Needs `auto_embed`, since without it embedding is the caller's job.
    """
    if not isinstance(update_query, Mapping):
        return
    if not document_class.beanie_model.settings.auto_embed:
        return
    for index in embedding_indexes(document_class):
        source = stored_path(document_class, source_of(index))
        vector = stored_path(document_class, index.path)
        if _may_change(update_query, source) and not _writes(
            update_query, vector
        ):
            warnings.warn(
                f"{document_class.__name__}: this update changes "
                f"'{index.source}' but not '{index.path}'. Updates that "
                "do not load the document cannot re-embed, so the stored "
                "vector now describes the old text. Save the whole document "
                "instead, write the vector in the same update, run "
                "`beanie.embedding_worker.run_embedding_worker()` (one per "
                "collection) to re-embed such changes, or use an "
                "AutoEmbedIndex, which Atlas keeps in sync.",
                StaleEmbeddingWarning,
                stacklevel=2,
            )


def _embed_action(
    *, clear_empty: bool
) -> Callable[["Document"], Awaitable[None]]:
    async def embed_vector_fields(self: "Document") -> None:
        # The function name is the action's name for `skip_actions=[...]`.
        await embed_pending([self], clear_empty=clear_empty)

    return embed_vector_fields


_EMBED_ON_INSERT = _embed_action(clear_empty=False)
_EMBED_ON_UPDATE = _embed_action(clear_empty=True)
EMBED_ACTION = _EMBED_ON_UPDATE.__name__


async def embed_for_write(
    documents: "Sequence[Document]",
    skipped: "Iterable[Any]",
    *,
    clear_empty: bool = True,
) -> None:
    """The embedding step of a write that does not run the hooks one document
    at a time (`insert_many`, a queued `insert_one`, `replace_many`): the same
    choice as the action of `insert()` and `save()`. The embedding is a
    system action that goes before the write: `skip_actions=["embed_vector_
    fields"]`, `skip_actions=[Before]` and `skip_actions_on` skip it. Inserts
    pass `clear_empty=False` so an explicit vector/fingerprint on an empty text
    is never cleared."""
    skipped = list(skipped)
    if EMBED_ACTION in skipped or Before in skipped:
        return
    await embed_pending(documents, clear_empty=clear_empty)


def register_embedding_action(document_class: type["Document"]) -> None:
    """Called while a Document class is initialized."""
    if not embedding_indexes(document_class):
        return
    # the paths are checked also when auto_embed is off: embed() and
    # reembed() use them too
    check_embedding_indexes(document_class)
    settings = document_class.beanie_model.settings
    if not settings.auto_embed:
        return
    # A fingerprint compares against the stored hash, so neither warning
    # below applies to an index that has one.
    needs_snapshot = any(
        index.fingerprint is None
        for index in embedding_indexes(document_class)
    )
    if needs_snapshot and not settings.use_state_management:
        warnings.warn(
            f"{document_class.__name__}: embeds on write, but "
            "use_state_management is off, so a changed text cannot be "
            "noticed on save() or replace() and an existing vector is kept; "
            "only a missing vector is filled in. Turn state management on, "
            "or call `await doc.embed()` / `Model.reembed(...)` after "
            "changing the text.",
            StaleEmbeddingWarning,
            stacklevel=2,
        )
    ActionRegistry.add_action(
        document_class=document_class,
        event_types=[EventTypes.INSERT],
        action_direction=ActionDirections.BEFORE,
        funct=_EMBED_ON_INSERT,
    )
    ActionRegistry.add_action(
        document_class=document_class,
        event_types=_UPDATE_EVENTS,
        action_direction=ActionDirections.BEFORE,
        funct=_EMBED_ON_UPDATE,
    )
