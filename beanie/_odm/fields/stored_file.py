"""
A file in GridFS that belongs to a field of a document.

```python
class User(Document):
    avatar: Annotated[StoredFile, FileRule(max_size=5_000_000)] = StoredFile()

await user.avatar.upload(stream, filename="me.png")   # bytes go to GridFS
await user.save()                                     # the metadata go to the document
data = await user.avatar.read()
```

The document holds only the metadata (`id`, `filename`, `content_type`,
`size`). The bytes live in a GridFS bucket of the model, named after its
collection (`users_files`). This module is storage only: what a file may be
(its type, its content) is checked by the application, with a pydantic
validator for the metadata or a `before_event` action that reads the file.

A field is bound to its document when the document is made, loaded, or
written, and that is how `upload` knows the database and the `FileRule` of
its field. A `StoredFile` that was never bound to a field refuses to upload.
"""

from __future__ import annotations

import inspect
import mimetypes
import weakref
from collections.abc import AsyncIterable, AsyncIterator, Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from gridfs.asynchronous import AsyncGridFSBucket
from gridfs.errors import NoFile
from pydantic import (
    BaseModel,
    PrivateAttr,
    ValidationInfo,
    model_validator,
)

from beanie._odm import binding
from beanie._odm.fields.marker import Marker
from beanie._odm.fields.object_id import PydanticObjectId
from beanie._odm.fields.stored_context import STORED_KEY, is_stored_row
from beanie._odm.utils.error_context import E, with_place
from beanie._time import utcnow
from beanie.exceptions._core import (
    CollectionNotInitializedError,
    FileMissingError,
    FileNotAttachedError,
    FileTooLargeError,
    ModelError,
)

if TYPE_CHECKING:
    from beanie.documents import Document

ORPHAN_AGE = 3600

# What only an upload or the database may set.
_UPLOAD_ONLY = ("id", "size", "content_type")


# the names before the rename, the same classes


class FileRule(Marker):
    """
    What a file field enforces while the bytes arrive, as a marker in
    `Annotated`. `max_size` is in bytes: a stream is cut when it passes it, and
    nothing of the file is kept.
    """

    max_size: int | None = None


Source = (
    bytes | bytearray | memoryview | AsyncIterable[bytes] | Iterable[bytes]
)


def _input_refusal(given: list[str]) -> ModelError:
    """The refusal of a fact of a file that comes from outside (a body, a call
    by hand, the file object of another document)."""
    verb = "is" if len(given) == 1 else "are"
    return ModelError(
        f"{', '.join(given)} {verb} set by upload, not by input",
        hint=(
            "Send only filename, and put the file in with the upload of "
            "the field, as `user.avatar.upload(...)`; a row read from "
            "the database is validated with context="
            f"{{{STORED_KEY!r}: True}}."
        ),
        code="stored_file_input",
    )


@dataclass(frozen=True, slots=True)
class _FileBinding:
    document_ref: weakref.ReferenceType[Any]
    model: type[Document]
    field: str
    database_ref: Any
    document_id: Any


class StoredFile(BaseModel):
    id: PydanticObjectId | None = None
    filename: str | None = None
    content_type: str | None = None
    size: int = 0

    @model_validator(mode="before")
    @classmethod
    def _metadata_comes_from_upload(
        cls, data: Any, info: ValidationInfo
    ) -> Any:
        """`id`, `size` and `content_type` are set by `upload` and by reading
        a row. Given from outside (a request body, a call by hand) they are
        refused: a client could name the file of another user."""
        if not isinstance(data, dict):
            return data
        if is_stored_row(info.context):
            return data
        given = [n for n in _UPLOAD_ONLY if data.get(n) not in (None, 0)]
        if not given:
            return data
        raise _input_refusal(given)

    _owner: _FileBinding | None = PrivateAttr(default=None)
    # files this field used to hold: removed when the document is written
    _stale: list[PydanticObjectId] = PrivateAttr(default_factory=list)
    # True after upload() on this copy until the document is written
    _dirty: bool = PrivateAttr(default=False)

    def __bool__(self) -> bool:
        return self.id is not None

    # ------------------------------------------------------------- the owner

    def _bind(self, document: Document, name: str) -> None:
        """Tell the file whose it is. A file that is the field of another
        document is refused: its id would let this document read and remove
        the file of that one (the same way in as an id in a request body)."""
        if self._owner is not None:
            current = self._owner.document_ref()
            if current is not None and current is not document:
                raise _input_refusal(["id"])
        self._owner = _FileBinding(
            document_ref=weakref.ref(document),
            model=type(document),
            field=name,
            database_ref=document._loaded_from,
            document_id=document.id,
        )

    def _binding(self) -> _FileBinding:
        if self._owner is not None:
            return self._owner
        raise FileNotAttachedError(
            "this file is not the field of a document: use the field of a "
            "document, as `user.avatar.upload(...)`",
            hint="Use the field of a document: user.avatar.upload(...).",
        )

    def _where(self) -> tuple[Document, str]:
        owner = self._binding()
        document = owner.document_ref()
        if document is not None:
            return document, owner.field
        raise self._placed(
            FileNotAttachedError(
                "the document of this file is gone; keep the document alive "
                "while modifying its file",
                hint="Keep a reference to the document when calling upload() "
                "or delete(), then save the document.",
            )
        )

    def _bucket(self) -> AsyncGridFSBucket:
        owner = self._binding()
        document = owner.document_ref()
        ref = (
            document._loaded_from
            if document is not None
            else owner.database_ref
        )
        return _bucket_for(owner.model, ref)

    def _rule(self) -> FileRule | None:
        document, name = self._where()
        for item in type(document).model_fields[name].metadata:
            if isinstance(item, FileRule):
                return item
        return None

    def _placed(self, error: E) -> E:
        """`error` with the collection, the id of the document and the name
        of this file field."""
        owner = self._binding()
        document = owner.document_ref()
        document_id = (
            document.id if document is not None else owner.document_id
        )
        ref = (
            document._loaded_from
            if document is not None
            else owner.database_ref
        )
        return with_place(
            error,
            model=owner.model,
            database=ref.database if ref is not None else None,
            document_id=document_id,
            field=owner.field,
        )

    def _require_file(self) -> PydanticObjectId:
        self._binding()
        if self.id is None:
            raise self._placed(
                FileNotAttachedError(
                    "this field has no file",
                    hint="Call upload() first to attach a file to this field.",
                )
            )
        return self.id

    # ---------------------------------------------------------------- upload

    async def upload(
        self,
        source: Source,
        *,
        filename: str,
        content_type: str | None = None,
    ) -> StoredFile:
        """
        Write a file into GridFS and make it the file of this field. `source`
        is bytes, or an iterator of bytes, plain or async (a request body, for
        one). The file that was here is removed when the document is saved.
        Nothing is kept if the stream fails or passes `max_size`.
        """
        self._where()
        rule = self._rule()
        limit = rule.max_size if rule is not None else None
        kind = content_type or mimetypes.guess_type(filename)[0]
        pieces: AsyncIterable[bytes] | Iterable[bytes]
        if isinstance(source, bytes | bytearray | memoryview):
            body = bytes(source)
            if limit is not None and len(body) > limit:
                raise FileTooLargeError(
                    f"a file of {len(body)} bytes is over the limit of "
                    f"{limit} bytes",
                    hint="Send a smaller file, or raise max_size in the FileRule of the field.",
                )
            pieces = [body]
        else:
            pieces = source
        grid_in = self._bucket().open_upload_stream(
            filename, metadata={"content_type": kind}
        )
        size = 0

        async def take(piece: bytes) -> None:
            nonlocal size
            size += len(piece)
            if limit is not None and size > limit:
                raise FileTooLargeError(
                    f"the file is over the limit of {limit} bytes",
                    hint="Send a smaller file, or raise the limit.",
                )
            await grid_in.write(piece)

        try:
            if isinstance(pieces, AsyncIterable):
                async for piece in pieces:
                    await take(piece)
            else:
                for piece in pieces:
                    await take(piece)
        except BaseException:
            await grid_in.abort()
            raise
        await grid_in.close()
        if self.id is not None:
            self._stale.append(self.id)
        self.id = grid_in._id
        self.filename = filename
        self.content_type = kind
        self.size = size
        self._dirty = True
        return self

    # ----------------------------------------------------------------- read

    async def _open(self) -> Any:
        file_id = self._require_file()
        try:
            return await self._bucket().open_download_stream(file_id)
        except NoFile:
            raise self._placed(
                FileMissingError(
                    f"GridFS has no file {file_id} (was it removed?)",
                    hint="Upload the file again, or call delete() on the field to clear it.",
                )
            ) from None

    async def stream(self) -> AsyncIterator[bytes]:
        """The file in pieces, for a response that is sent as it is read."""
        grid_out = await self._open()
        try:
            while True:
                piece = await grid_out.readchunk()
                if not piece:
                    return
                yield piece
        finally:
            await grid_out.close()

    async def read(self) -> bytes:
        """The whole file in memory. Use `stream` for a big one."""
        grid_out = await self._open()
        try:
            return await grid_out.read()
        finally:
            await grid_out.close()

    async def head(self, count: int = 1024) -> bytes:
        """The first `count` bytes, for a check of the type."""
        grid_out = await self._open()
        try:
            return await grid_out.read(count)
        finally:
            await grid_out.close()

    async def download_to(self, sink: Any) -> None:
        """Write the file into an object with `write`, plain or async."""
        async for piece in self.stream():
            result = sink.write(piece)
            if inspect.isawaitable(result):
                await result

    # --------------------------------------------------------------- remove

    async def delete(self) -> None:
        """Remove the file from GridFS now and empty the field."""
        self._where()
        if self.id is None:
            return
        await _remove(self._bucket(), self.id)
        self.id = None
        self.filename = None
        self.content_type = None
        self.size = 0

    @staticmethod
    async def remove_orphans(
        model: type[Document], older_than: float = ORPHAN_AGE
    ) -> int:
        """
        Remove the files of a model that no document names, and return how many
        were removed. A file younger than `older_than` seconds is left alone:
        it may be on its way to a save. Run it from time to time, for example
        from a scheduled job.

        The files of a collection live in one bucket, so a file is an orphan
        only when no class of the collection names it: the file fields of the
        whole class family are read (the top class and its members), not only
        those of `model`.

        :raises CollectionNotInitializedError: `model`, or a class of its
            family, was not set up by `init_beanie`: the classes of the
            collection are not all known, and nothing is removed
        """
        names = _file_fields_of_the_collection(model)
        if not names:
            return 0
        collection = model.get_pymongo_collection()
        bucket = AsyncGridFSBucket(
            collection.database, bucket_name=bucket_name(model)
        )
        named: set[Any] = set()
        for name in names:
            named.update(await collection.distinct(f"{name}.id"))
        horizon = utcnow() - timedelta(seconds=older_than)
        removed = 0
        async for found in bucket.find({"uploadDate": {"$lte": horizon}}):
            if found._id not in named:
                await _remove(bucket, found._id)
                removed += 1
        return removed


# ------------------------------------------------------------------ helpers


async def _remove(bucket: AsyncGridFSBucket, file_id: Any) -> None:
    try:
        await bucket.delete(file_id)
    except NoFile:
        return


_FIELDS: dict[type, tuple[str, ...]] = {}


def file_fields(model: type) -> tuple[str, ...]:
    """The names of the fields of a model that are a `StoredFile`."""
    found = _FIELDS.get(model)
    if found is None:
        fields = getattr(model, "model_fields", {})
        found = tuple(
            name
            for name, info in fields.items()
            if isinstance(info.annotation, type)
            and issubclass(info.annotation, StoredFile)
        )
        _FIELDS[model] = found
    return found


def _file_fields_of_the_collection(model: type[Document]) -> tuple[str, ...]:
    """The names of the file fields of every class that lives in the
    collection of `model`: the family top and its members (classes that are
    not in one family do not share a collection, `init_beanie` refuses it).

    :raises CollectionNotInitializedError: `model` is not set up
    """
    if binding.bound(model) is None:
        raise CollectionNotInitializedError(
            f"{model.__name__} was not set up by init_beanie, so the classes "
            "that share its collection are not known",
            hint="Call init_beanie with the model (and its family) first; "
            "no file was removed.",
        )
    top = model
    while (parent := binding.family_of(top).parent) is not None:
        top = parent
    classes = [top, *binding.family_of(top).children.values()]
    # only a class family shares a collection with the classes below its top
    unknown = (
        [
            member
            for member in _subclasses_of(top)
            if member not in classes and binding.bound(member) is None
        ]
        if top.beanie_model.settings.is_root
        else []
    )
    if unknown:
        raise CollectionNotInitializedError(
            f"{', '.join(sorted(m.__name__ for m in unknown))} belong(s) to "
            f"the class family of {model.__name__} but init_beanie has not "
            "set them up, so their file fields are not known and their "
            "files would look like orphans",
            hint="Give every class of the family to init_beanie before "
            "remove_orphans; no file was removed.",
        )
    names: dict[str, None] = {}
    for member in classes:
        for name in file_fields(member):
            names[name] = None
    return tuple(names)


def _subclasses_of(top: type) -> list[type]:
    """Every class below `top`, whether it is set up or not."""
    found: list[type] = []
    children: list[type] = top.__subclasses__()
    for child in children:
        found.append(child)
        found.extend(_subclasses_of(child))
    return found


def bucket_name_for(collection: str) -> str:
    """The GridFS bucket name for a collection."""
    return f"{collection}_files"


def bucket_name(model: type[Document]) -> str:
    name = model.beanie_model.collection_name
    if not name:
        raise CollectionNotInitializedError(
            f"{model.__name__} has no collection name",
            hint="Call init_beanie before using StoredFile on this model.",
        )
    return bucket_name_for(name)


def _database_for(model: type[Document], ref: Any) -> Any:
    return (
        ref.database
        if ref is not None
        else model.get_pymongo_collection().database
    )


def _bucket_for(model: type[Document], ref: Any) -> AsyncGridFSBucket:
    return AsyncGridFSBucket(
        _database_for(model, ref), bucket_name=bucket_name(model)
    )


def bucket_of(document: Document) -> AsyncGridFSBucket:
    """The bucket of a document: in the database it belongs to."""
    return _bucket_for(type(document), document._loaded_from)


def bind_files(document: Document) -> None:
    """Tell the file fields of a document whose they are."""
    for name in file_fields(type(document)):
        value = getattr(document, name, None)
        if isinstance(value, StoredFile):
            value._bind(document, name)


def untouched_file_fields(
    document: Document,
) -> list[tuple[str, PydanticObjectId]]:
    """`(stored_key, file_id)` for each `StoredFile` field that still holds
    a stored file id and was not replaced by `upload()` on this copy."""
    untouched: list[tuple[str, PydanticObjectId]] = []
    fields = type(document).model_fields
    for name in file_fields(type(document)):
        value: StoredFile = getattr(document, name)
        if value.id is not None and not value._dirty:
            info = fields[name]
            key = info.alias if info.alias is not None else name
            untouched.append((key, value.id))
    return untouched


async def flush_stale(document: Document) -> None:
    """After a write: remove the files that the fields no longer name, unless
    the stored document in MongoDB still references that file id."""
    model = type(document)
    fields = model.model_fields
    for name in file_fields(model):
        value: StoredFile = getattr(document, name)
        value._dirty = False
        if not value._stale:
            continue
        collection = _database_for(model, document._loaded_from)[
            model.get_pymongo_collection().name
        ]
        bucket = bucket_of(document)
        stale, value._stale = value._stale, []
        info = fields[name]
        key = info.alias if info.alias is not None else name
        for file_id in stale:
            still_used = await collection.find_one(
                {"_id": document.id, f"{key}.id": file_id},
                {"_id": 1},
            )
            if still_used is None:
                await _remove(bucket, file_id)


async def release_files(document: Document) -> None:
    """After a delete: remove every file the document names."""
    bucket = None
    for name in file_fields(type(document)):
        value = getattr(document, name, None)
        if not isinstance(value, StoredFile):
            continue
        bucket = bucket or bucket_of(document)
        for file_id in [*value._stale, value.id]:
            if file_id is not None:
                await _remove(bucket, file_id)
        value._stale = []
