"""
Where the keys typed in the panel are kept.

Two vaults, one contract. The shared modes (server, embedded) use the
`MongoKeyVault`: one row of the service collection for each person and
session, a key sealed with AES-GCM (the same seal as encrypted fields) under
a key derived from the secret of the panel, so every process of the panel
finds the key a person typed in another one. The local mode is one process
on the machine of one person and writes nothing to the database it looks at:
it uses the `MemoryKeyVault`.

A row lives for an hour without use (a TTL index sweeps it, and a row past
its time is never read; a row that is not of the format is no keys and its id
is logged). The seal is made with the current secret and opened
with the current or any previous one, so a rotation of the secret does not
lose keys; a key opened with a previous secret is sealed again with the
current one. The row id and the provider name are the authenticated context
of a seal, so a sealed key moved to another row does not open. A key that no
secret opens is reported as unreadable and the person types it again.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field
from pymongo import IndexModel
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie._encryption import _backend
from beanie._odm.fields.encrypted import AesGcm256
from beanie._odm.service_records import (
    ServiceRecords,
    stored_row,
    ttl_index,
    unique_index,
)
from beanie._time import as_utc, utcnow
from beanie.auth import Secrets
from beanie.exceptions import ProviderKeyError, StoredDataError
from beanie.platform.admin._keys import Secret, Who
from beanie.platform.admin._store_indexes import make_store_indexes

log = logging.getLogger("beanie.platform.admin")

EXPIRY_INDEX = "provider_keys_expiry"
LABEL = "admin.keys"
IDLE = dt.timedelta(hours=1)
TOUCH_EVERY = dt.timedelta(seconds=60)
MAX_PROVIDERS = 20  # keys of one person and session
MAX_SESSIONS = 200  # sessions of the memory vault
ROW_CHARS = 64 + len("keys:")  # a SHA-256 in hex, see `_row_id`


class ProviderKeyData(BaseModel):
    """What a stored row of keys holds: the sealed key of each provider (a
    value that is not a sealed key is read as a key that does not open), and
    the time the row runs out."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    holder: str = Field(max_length=ROW_CHARS)
    keys: dict[str, Any] = Field(max_length=MAX_PROVIDERS)
    expires: dt.datetime


class ProviderKeyRow(ProviderKeyData, Document):
    """The stored row; the class of a service collection adds its collection
    name. A person and session have one row (a unique index on `holder`)."""


def _make_record(service: str) -> type[ProviderKeyRow]:
    class ProviderKeyRecord(ProviderKeyRow):
        class Settings:
            name = f"{service}_provider_keys"
            indexes = _indexes()

    return ProviderKeyRecord


def _indexes() -> list[IndexModel]:
    return [ttl_index(EXPIRY_INDEX), unique_index("holder")]


_KEYS = ServiceRecords(
    "beanie/platform/admin/_key_vault.py:_KEYS", _make_record
)


@dataclass(frozen=True, slots=True)
class Held:
    """What a person has typed: keys that open, and names of those that do
    not (sealed under a secret that is gone)."""

    keys: Mapping[str, Secret]
    unreadable: frozenset[str] = frozenset()


class KeyVault(Protocol):
    """Keeps the keys typed by people, for a limited time."""

    async def load(self, who: Who) -> Held: ...

    async def put(self, who: Who, provider: str, key: str) -> None: ...

    async def remove(self, who: Who, provider: str) -> None: ...

    # forgets every key of a session that has ended
    async def end(self, who: Who) -> None: ...


@dataclass(slots=True)
class _Typed:
    keys: dict[str, Secret]
    touched: float


class MemoryKeyVault:
    """The keys of the local mode: in memory, an hour without use."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        idle: float = IDLE.total_seconds(),
    ) -> None:
        self._clock = clock
        self._idle = idle
        self._typed: dict[Who, _Typed] = {}

    def _sweep(self) -> None:
        now = self._clock()
        for who, typed in list(self._typed.items()):
            if now - typed.touched > self._idle:
                del self._typed[who]
        while len(self._typed) > MAX_SESSIONS:
            oldest = min(self._typed, key=lambda w: self._typed[w].touched)
            del self._typed[oldest]

    async def load(self, who: Who) -> Held:
        self._sweep()
        typed = self._typed.get(who)
        if typed is None:
            return Held({})
        typed.touched = self._clock()
        return Held(dict(typed.keys))

    async def put(self, who: Who, provider: str, key: str) -> None:
        self._sweep()
        typed = self._typed.setdefault(who, _Typed({}, 0.0))
        typed.keys[provider] = Secret(key)
        typed.touched = self._clock()
        self._sweep()  # keeps the number of sessions within the bound

    async def remove(self, who: Who, provider: str) -> None:
        typed = self._typed.get(who)
        if typed is not None:
            typed.keys.pop(provider, None)

    async def end(self, who: Who) -> None:
        self._typed.pop(who, None)


def _row_id(who: Who) -> str:
    """The id of the row of a person and session: a hash, no name in it."""
    text = json.dumps(list(who), separators=(",", ":"))
    return "keys:" + hashlib.sha256(text.encode()).hexdigest()


def _same(key: bytes) -> Callable[[str, int], bytes]:
    """The key of every name and version: all our seals use the one name."""
    return lambda _name, _version: key


class MongoKeyVault:
    """The keys of the shared modes: sealed rows of
    `<service_collection>_provider_keys`."""

    def __init__(
        self,
        database: Callable[[], Awaitable[AsyncDatabase[Any]]],
        service: str,
        secrets: Secrets,
        *,
        clock: Callable[[], dt.datetime] = utcnow,
        idle: dt.timedelta = IDLE,
    ) -> None:
        self._database = database
        self._service = service
        self._keys = secrets.derive_all(LABEL)  # the current one first
        self._clock = clock
        self._idle = idle
        self._rows: AsyncCollection[Any] | None = None

    async def _collection(self) -> AsyncCollection[Any]:
        if self._rows is None:
            database = await self._database()
            record = await _KEYS.bound(self._service, database)
            rows = record.get_pymongo_collection(database)
            await make_store_indexes(
                rows,
                _indexes(),
                what="the provider keys",
                name=f"{self._service}_provider_keys",
            )
            self._rows = rows
        return self._rows

    def _seal(self, row: str, provider: str, key: str) -> bytes:
        return _backend.seal(
            AesGcm256(),
            self._keys[0],
            LABEL,
            f"{row}:{provider}",
            key.encode(),
        )

    def _open(
        self, row: str, provider: str, sealed: Any
    ) -> tuple[str, bool] | None:
        """The key, and whether a previous secret opened it; None if none
        of the secrets does."""
        if not isinstance(sealed, bytes):
            return None  # a row that somebody changed by hand
        for number, secret in enumerate(self._keys):
            try:
                plain = _backend.unseal(
                    sealed,
                    _same(secret),
                    f"{row}:{provider}",
                )
            except StoredDataError:
                continue
            return plain.decode(), number > 0
        return None

    async def _live(
        self, rows: AsyncCollection[Any], row: str
    ) -> ProviderKeyData | None:
        return stored_row(
            ProviderKeyData,
            await rows.find_one(
                {"holder": row, "expires": {"$gt": self._clock()}}
            ),
            log,
        )

    async def load(self, who: Who) -> Held:
        rows = await self._collection()
        row = _row_id(who)
        found = await self._live(rows, row)
        if found is None:
            return Held({})
        now = self._clock()
        opened: dict[str, Secret] = {}
        unreadable: set[str] = set()
        for provider, sealed in found.keys.items():
            result = self._open(row, provider, sealed)
            if result is None:
                unreadable.add(provider)
                continue
            key, old = result
            opened[provider] = Secret(key)
            if old:
                # sealed again with the current secret; a change by another
                # process in between wins, and is read the next time
                await rows.update_one(
                    {"holder": row, f"keys.{provider}": sealed},
                    {
                        "$set": {
                            f"keys.{provider}": self._seal(row, provider, key)
                        }
                    },
                )
        if as_utc(found.expires) - now < self._idle - TOUCH_EVERY:
            await rows.update_one(
                {"holder": row}, {"$set": {"expires": now + self._idle}}
            )
        return Held(opened, frozenset(unreadable))

    async def put(self, who: Who, provider: str, key: str) -> None:
        rows = await self._collection()
        row = _row_id(who)
        now = self._clock()
        expires = now + self._idle
        sealed = self._seal(row, provider, key)
        # a row past its time must not come back to life with its old keys
        await rows.delete_one({"holder": row, "expires": {"$lte": now}})
        conditional_filter: dict[str, Any] = {
            "holder": row,
            "$or": [
                {f"keys.{provider}": {"$exists": True}},
                {
                    "$expr": {
                        "$lt": [
                            {
                                "$size": {
                                    "$objectToArray": {
                                        "$ifNull": ["$keys", {}]
                                    }
                                }
                            },
                            MAX_PROVIDERS,
                        ]
                    }
                },
            ],
        }
        update = {"$set": {f"keys.{provider}": sealed, "expires": expires}}
        updated = await rows.update_one(conditional_filter, update)
        if updated.matched_count:
            return
        try:
            await rows.insert_one(
                {"holder": row, "keys": {provider: sealed}, "expires": expires}
            )
            return
        except DuplicateKeyError:
            retry = await rows.update_one(conditional_filter, update)
            if retry.matched_count:
                return
            raise ProviderKeyError(
                f"at most {MAX_PROVIDERS} provider keys are kept for a session",
                hint="Delete a key you do not use on the Keys page.",
            ) from None

    async def remove(self, who: Who, provider: str) -> None:
        rows = await self._collection()
        row = _row_id(who)
        await rows.update_one(
            {"holder": row}, {"$unset": {f"keys.{provider}": ""}}
        )
        await rows.delete_one({"holder": row, "keys": {}})

    async def end(self, who: Who) -> None:
        rows = await self._collection()
        await rows.delete_one({"holder": _row_id(who)})
