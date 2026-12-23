"""
Where the notebooks of a person are kept.

A notebook is a document of its owner, not of a panel session: it stays until
the person deletes it. Two kinds of store keep the same thing behind one
interface: `CollectionStore` (a card with the compressed .ipynb file in the
protected collection `_beanie_admin_notebooks`) and `FileStore` (the .ipynb
files in a folder, for the local panel mode, so Jupyter, VS Code and git can
open them).

Rules both kinds follow:
- A file over the ceiling `max_file_compressed` (the size after compression)
  is refused with the limit named, and what is stored stays as it was: the
  code of a person is never dropped quietly.
- A save names the revision it read. Another browser that saved first makes
  the second save fail with `conflict`, so nobody overwrites the other.
- A person sees only their own notebooks.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
import tempfile
import threading
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from bson import Binary
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.errors import DuplicateKeyError

from beanie._time import utcnow
from beanie.exceptions import NotebookError
from beanie.notebook._limits import LIMITS, NotebookLimits

__all__ = [
    "CollectionStore",
    "FileStore",
    "NotebookStore",
    "StoredNotebook",
    "StoredSummary",
]

ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
OWNER = re.compile(r"^[A-Za-z0-9_@+-][A-Za-z0-9_@.+-]{0,127}$")


@dataclass(frozen=True)
class StoredSummary:
    """One line of the list of the notebooks of a person."""

    id: str
    title: str
    revision: int
    size: int  # bytes of the compressed file
    updated: dt.datetime


@dataclass(frozen=True)
class StoredNotebook:
    id: str
    owner: str | None
    title: str
    ipynb: dict[str, Any]
    revision: int


class NotebookStore(Protocol):
    """What the panel needs from a store of notebooks."""

    def with_limits(self, limits: NotebookLimits) -> NotebookStore: ...

    async def list_of(self, owner: str | None) -> list[StoredSummary]: ...

    async def load(
        self, owner: str | None, notebook_id: str
    ) -> StoredNotebook | None: ...

    async def save(
        self,
        owner: str | None,
        notebook_id: str,
        title: str,
        ipynb: dict[str, Any],
        *,
        revision: int | None,
    ) -> StoredNotebook: ...

    async def delete(self, owner: str | None, notebook_id: str) -> bool: ...


def _conflict() -> NotebookError:
    return NotebookError(
        "the notebook was changed in another browser since you opened it",
        "conflict",
        hint="Reload the notebook to see the other change, then save again.",
    )


def _pack(ipynb: dict[str, Any], limits: NotebookLimits) -> bytes:
    """The compressed file, or the refusal that names the ceiling."""
    raw = json.dumps(ipynb, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    if len(raw) > limits.max_upload:
        # a file that is small compressed but huge unpacked could be saved
        # and never read again: the same bound as the one of `_unpack`
        raise NotebookError(
            f"the notebook is {len(raw)} bytes unpacked, over the limit of "
            f"{limits.max_upload} bytes (max_upload); nothing was saved and "
            "the stored notebook is unchanged",
            "notebook_size",
            hint="Clear the output of some cells or export the notebook, "
            "then save again.",
        )
    body = zlib.compress(raw, 6)
    if len(body) > limits.max_file_compressed:
        raise NotebookError(
            f"the notebook is {len(body)} bytes compressed, over the limit "
            f"of {limits.max_file_compressed} bytes (max_file_compressed); "
            "nothing was saved and the stored notebook is unchanged",
            "notebook_size",
            hint="Clear the output of some cells or export the notebook, "
            "then save again.",
        )
    return body


def _unpack(body: bytes, limits: NotebookLimits) -> dict[str, Any]:
    """The file of a card. A body that is not a notebook is said, not guessed;
    the size of what it unpacks to is bounded like an upload."""
    unpacker = zlib.decompressobj()
    try:
        raw = unpacker.decompress(body, limits.max_upload)
        found = json.loads(raw)
    except (zlib.error, ValueError) as error:
        raise _damaged() from error
    if unpacker.unconsumed_tail or not isinstance(found, dict):
        raise _damaged()
    return found


def _damaged() -> NotebookError:
    return NotebookError(
        "the stored notebook cannot be read",
        "notebook_stored",
        hint="Export what you can from another copy, or delete this "
        "notebook and make a new one.",
    )


class CollectionStore:
    """The notebooks as cards of one collection of the service database.

    The collection is given, or a function that gives it when it is needed
    (the panel connects to its database late, so it cannot give it earlier)."""

    def __init__(
        self,
        collection: AsyncCollection[Any]
        | Callable[[], Awaitable[AsyncCollection[Any]]],
        limits: NotebookLimits = LIMITS,
    ) -> None:
        self._source = collection
        self._found: AsyncCollection[Any] | None = None
        self._limits = limits

    def with_limits(self, limits: NotebookLimits) -> CollectionStore:
        other = CollectionStore(self._source, limits)
        other._found = self._found
        return other

    async def _cards(self) -> AsyncCollection[Any]:
        if self._found is None:
            source = self._source
            cards = (
                source
                if isinstance(source, AsyncCollection)
                else await source()
            )
            await cards.create_index([("owner", 1), ("updated", -1)])
            self._found = cards
        return self._found

    async def list_of(self, owner: str | None) -> list[StoredSummary]:
        found = (
            (await self._cards())
            .find(
                {"owner": owner},
                {"title": 1, "revision": 1, "size": 1, "updated": 1},
            )
            .sort("updated", -1)
        )
        return [
            StoredSummary(
                str(card["_id"]),
                str(card.get("title", "")),
                int(card["revision"]),
                int(card.get("size", 0)),
                card["updated"],
            )
            async for card in found
        ]

    async def load(
        self, owner: str | None, notebook_id: str
    ) -> StoredNotebook | None:
        card = await (await self._cards()).find_one(
            {"_id": notebook_id, "owner": owner}
        )
        if card is None:
            return None
        return StoredNotebook(
            str(card["_id"]),
            owner,
            str(card.get("title", "")),
            _unpack(bytes(card["body"]), self._limits),
            int(card["revision"]),
        )

    async def save(
        self,
        owner: str | None,
        notebook_id: str,
        title: str,
        ipynb: dict[str, Any],
        *,
        revision: int | None,
    ) -> StoredNotebook:
        body = _pack(ipynb, self._limits)
        now = utcnow()
        if revision is None:
            try:
                await (await self._cards()).insert_one(
                    {
                        "_id": notebook_id,
                        "owner": owner,
                        "title": title,
                        "body": Binary(body),
                        "size": len(body),
                        "revision": 1,
                        "updated": now,
                    }
                )
            except DuplicateKeyError as error:
                raise _conflict() from error
            return StoredNotebook(notebook_id, owner, title, ipynb, 1)
        done = await (await self._cards()).update_one(
            {"_id": notebook_id, "owner": owner, "revision": revision},
            {
                "$set": {
                    "title": title,
                    "body": Binary(body),
                    "size": len(body),
                    "updated": now,
                },
                "$inc": {"revision": 1},
            },
        )
        if done.matched_count != 1:
            raise _conflict()
        return StoredNotebook(notebook_id, owner, title, ipynb, revision + 1)

    async def delete(self, owner: str | None, notebook_id: str) -> bool:
        done = await (await self._cards()).delete_one(
            {"_id": notebook_id, "owner": owner}
        )
        return done.deleted_count == 1


class FileStore:
    """The notebooks as .ipynb files: `root/<owner>/<notebook id>.ipynb`.

    The file is a valid notebook. The title and the revision live in
    `metadata.beanie`. One panel process writes the folder, so a lock of the
    process orders the saves; the write goes to a temporary file that replaces
    the old one, so a crash leaves the old file whole."""

    def __init__(
        self, root: Path | str, limits: NotebookLimits = LIMITS
    ) -> None:
        self._root = Path(root)
        self._limits = limits
        self._lock = threading.Lock()

    def with_limits(self, limits: NotebookLimits) -> FileStore:
        other = FileStore(self._root, limits)
        other._lock = self._lock
        return other

    def _path(self, owner: str | None, notebook_id: str) -> Path | None:
        if not ID.fullmatch(notebook_id):
            return None
        if owner is None:
            return self._root / f"{notebook_id}.ipynb"
        if not OWNER.fullmatch(owner):
            return None
        return self._root / owner / f"{notebook_id}.ipynb"

    def _need_path(self, owner: str | None, notebook_id: str) -> Path:
        path = self._path(owner, notebook_id)
        if path is None:
            raise NotebookError(
                "this owner or notebook id cannot be a file name",
                "notebook_name",
                hint="Use letters, digits, '-' and '_' in the id.",
            )
        return path

    @staticmethod
    def _read(
        path: Path, limits: NotebookLimits, owner: str | None = None
    ) -> StoredNotebook | None:
        try:
            body = path.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError as error:
            raise NotebookError(
                f"the stored notebook cannot be read: {error.strerror}",
                "notebook_read",
                hint="Check the rights of the notebook folder and file.",
            ) from error
        try:
            found = json.loads(body)
        except ValueError as error:
            raise _damaged() from error
        if not isinstance(found, dict):
            raise _damaged()
        metadata = found.get("metadata", {})
        ours = (
            metadata.get("beanie", {}) if isinstance(metadata, dict) else None
        )
        revision = ours.get("revision", 1) if isinstance(ours, dict) else None
        if (
            not isinstance(metadata, dict)
            or not isinstance(ours, dict)
            or not isinstance(revision, int)
            or isinstance(revision, bool)
            or not isinstance(found.get("cells", []), list)
        ):
            raise _damaged()
        title = str(ours.get("title", path.stem))
        own = {k: v for k, v in ours.items() if k != "revision"}
        found["metadata"] = {**metadata, "beanie": own}
        return StoredNotebook(path.stem, owner, title, found, revision)

    async def list_of(self, owner: str | None) -> list[StoredSummary]:
        folder = self._path(owner, "x")
        if folder is None:
            return []

        def scan() -> list[StoredSummary]:
            found = []
            for path in folder.parent.glob("*.ipynb"):
                if not ID.fullmatch(path.stem):
                    continue  # not a notebook of ours
                try:
                    got = self._read(path, self._limits, owner)
                except NotebookError:
                    got = None  # shown as damaged: it can still be deleted
                    title, revision = f"(damaged file {path.stem})", 0
                else:
                    if got is None:
                        continue
                    title, revision = got.title, got.revision
                stat = path.stat()
                found.append(
                    StoredSummary(
                        path.stem,
                        title,
                        revision,
                        stat.st_size,
                        dt.datetime.fromtimestamp(stat.st_mtime, dt.UTC),
                    )
                )
            return sorted(found, key=lambda item: item.updated, reverse=True)

        return await asyncio.to_thread(scan)

    async def load(
        self, owner: str | None, notebook_id: str
    ) -> StoredNotebook | None:
        path = self._path(owner, notebook_id)
        if path is None:
            return None
        return await asyncio.to_thread(self._read, path, self._limits, owner)

    async def save(
        self,
        owner: str | None,
        notebook_id: str,
        title: str,
        ipynb: dict[str, Any],
        *,
        revision: int | None,
    ) -> StoredNotebook:
        path = self._need_path(owner, notebook_id)
        _pack(ipynb, self._limits)  # the ceiling is the same as in a card
        return await asyncio.to_thread(
            self._write, path, owner, title, ipynb, revision
        )

    def _write(
        self,
        path: Path,
        owner: str | None,
        title: str,
        ipynb: dict[str, Any],
        revision: int | None,
    ) -> StoredNotebook:
        with self._lock:
            have = self._read(path, self._limits, owner)
            if (revision is None) != (have is None) or (
                have is not None and have.revision != revision
            ):
                raise _conflict()
            number = 1 if have is None else have.revision + 1
            metadata = dict(ipynb.get("metadata", {}))
            metadata["beanie"] = {
                **metadata.get("beanie", {}),
                "title": title,
                "revision": number,
            }
            text = json.dumps(
                {**ipynb, "metadata": metadata}, indent=1, ensure_ascii=False
            )
            temporary = ""
            try:
                # the folders are for their owner only (the files are
                # readable, so Jupyter and git can use them)
                path.parent.parent.mkdir(
                    mode=0o700, parents=True, exist_ok=True
                )
                path.parent.mkdir(mode=0o700, exist_ok=True)
                handle, temporary = tempfile.mkstemp(
                    dir=path.parent, suffix=".tmp"
                )
                with os.fdopen(
                    handle, "w", encoding="utf-8", newline="\n"
                ) as out:
                    out.write(text + "\n")
                    out.flush()
                    os.fsync(out.fileno())
                os.chmod(temporary, 0o644)  # a file for Jupyter and git
                os.replace(temporary, path)
            except OSError as error:
                raise NotebookError(
                    f"the notebook could not be written: {error.strerror}",
                    "notebook_write",
                    hint="Check that the folder of the notebooks exists, "
                    "is writable and that no other program holds the file.",
                ) from error
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)
        return StoredNotebook(path.stem, owner, title, ipynb, number)

    async def delete(self, owner: str | None, notebook_id: str) -> bool:
        path = self._path(owner, notebook_id)
        if path is None:
            return False

        def remove() -> bool:
            with self._lock:
                try:
                    path.unlink()
                except FileNotFoundError:
                    return False
                except OSError as error:
                    raise NotebookError(
                        f"the notebook could not be deleted: {error.strerror}",
                        "notebook_write",
                        hint="Check the rights of the notebook folder.",
                    ) from error
                return True

        return await asyncio.to_thread(remove)
