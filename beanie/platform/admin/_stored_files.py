"""
Stored files in the panel: a field made by `StoredFile` shows a Download link,
and the file is sent as a download, never shown in the page.

The document is what allows the download: it is read with the same checks as
its page (the role), and only a file that a field of the model declared as a
`StoredFile` can be sent (a collection without a model keeps the shape check).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from types import NoneType, UnionType
from typing import Annotated, Any, Union, get_args, get_origin
from urllib.parse import quote

from bson import ObjectId
from fastapi.responses import PlainTextResponse, StreamingResponse
from gridfs.asynchronous import AsyncGridFSBucket
from gridfs.errors import NoFile
from pydantic import BaseModel

from beanie._odm.fields.stored_file import StoredFile, bucket_name_for
from beanie.exceptions._admin import ModelAdminError
from beanie.platform.admin._models import field_at

FILE_KEYS = frozenset({"id", "filename", "size"})


def stored_file(value: Any) -> tuple[ObjectId, str] | None:
    """The id and the name of a file, if the value has the shape of a `StoredFile`."""
    if not isinstance(value, Mapping) or not value.keys() >= FILE_KEYS:
        return None
    file_id = value["id"]
    if not isinstance(file_id, ObjectId):
        return None
    return file_id, str(value.get("filename") or "file")


def _is_file(annotation: Any) -> bool:
    """True when an annotation is `StoredFile`, alone, in `Annotated` or in an
    optional."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return _is_file(get_args(annotation)[0])
    if origin is Union or origin is UnionType:
        return any(
            _is_file(a) for a in get_args(annotation) if a is not NoneType
        )
    return isinstance(annotation, type) and issubclass(annotation, StoredFile)


def declares_file(model: type[BaseModel], path: str) -> bool:
    """True when the field at a dotted path of stored keys is declared as a
    `StoredFile`. A key that is only the Python name of an aliased field is
    not a field of the stored document, so it declares nothing."""
    try:
        found = field_at(model, path, stored_only=True)
    except ModelAdminError:
        return False
    return _is_file(found.annotation)


def file_at(
    document: Mapping[str, Any], path: str
) -> tuple[ObjectId, str] | None:
    """The stored file at a dotted path of a document, or None."""
    value: Any = document
    for key in path.split("."):
        if not isinstance(value, Mapping) or key not in value:
            return None
        value = value[key]
    return stored_file(value)


def disposition(filename: str) -> str:
    """An attachment header that no file name can break out of."""
    return f"attachment; filename*=UTF-8''{quote(filename, safe='')}"


async def send_file(
    database: Any, collection: str, file_id: ObjectId, filename: str
) -> Any:
    """Stream a file of the bucket of a collection as a download."""
    bucket = AsyncGridFSBucket(
        database, bucket_name=bucket_name_for(collection)
    )
    try:
        grid_out = await bucket.open_download_stream(file_id)
    except NoFile:
        return PlainTextResponse("the file is not in the database", 404)

    async def pieces() -> AsyncIterator[bytes]:
        try:
            while True:
                piece = await grid_out.readchunk()
                if not piece:
                    return
                yield piece
        finally:
            await grid_out.close()

    return StreamingResponse(
        pieces(),
        media_type="application/octet-stream",
        headers={
            "content-disposition": disposition(filename),
            "content-length": str(grid_out.length),
        },
    )
