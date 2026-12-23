"""MongoDB session store for container notebooks across panel pods.

Each running container notebook is recorded as a Beanie Document in
``<service_collection>_container_sessions``, with a TTL index on ``expires``
and a partial unique index on ``(owner, notebook)`` while ``active=True``.

When a container stops, the row is marked ``active=False`` with a short expiry
grace rather than deleted immediately: the unique active slot opens at once for
a restart, while any delayed ``notebook_stop`` event arriving on another pod
can still attribute the journal entry to the right owner and notebook.
"""

from __future__ import annotations

import datetime as dt
import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict
from pymongo import IndexModel

from beanie import Document
from beanie._odm.service_records import (
    ServiceRecords,
    ttl_index,
    unique_index,
)
from beanie._time import utcnow
from beanie.platform.admin._store_indexes import make_store_indexes

EXPIRY_INDEX = "container_notebook_expiry"
ACTIVE_INDEX = "container_notebook_active"
DEFAULT_TTL = dt.timedelta(hours=24)
STOPPED_GRACE = dt.timedelta(minutes=5)


class ContainerSessionData(BaseModel):
    """What a stored container session holds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: str
    owner: str | None
    notebook: str
    runner: str = ""
    active: bool
    updated: dt.datetime
    expires: dt.datetime


class ContainerSessionDocument(ContainerSessionData, Document):
    """The stored row; the class of a service collection adds its collection
    name. A session has one row (a unique index on `session_id`)."""

    model_config = ConfigDict(frozen=False)


def _indexes() -> list[IndexModel]:
    return [
        ttl_index(EXPIRY_INDEX),
        unique_index("session_id"),
        IndexModel(
            [("owner", 1), ("notebook", 1)],
            unique=True,
            partialFilterExpression={"active": True},
            name=ACTIVE_INDEX,
        ),
    ]


def _make_record(service: str) -> type[ContainerSessionDocument]:
    class ContainerSessionRecord(ContainerSessionDocument):
        class Settings:
            name = f"{service}_container_sessions"
            indexes = _indexes()

    return ContainerSessionRecord


_SESSIONS = ServiceRecords(
    "beanie/platform/admin/_notebook_sessions.py:_SESSIONS", _make_record
)


@dataclass(frozen=True, slots=True)
class ContainerSessionRow:
    """One active container notebook session stored in MongoDB."""

    session_id: str
    owner: str | None
    notebook: str
    runner: str


class ContainerSessionStore:
    """Store of the container notebook sessions in the service database."""

    def __init__(
        self,
        database: Callable[[], Any],
        service: str,
        *,
        ttl: dt.timedelta = DEFAULT_TTL,
        stopped_grace: dt.timedelta = STOPPED_GRACE,
        clock: Callable[[], dt.datetime] = utcnow,
    ) -> None:
        self._database = database
        self._service = service
        self._ttl = ttl
        self._stopped_grace = stopped_grace
        self._clock = clock
        self._ready = False

    async def _bound(self) -> tuple[type[ContainerSessionDocument], Any]:
        """The class bound to the database, and the database."""
        database = self._database()
        if inspect.isawaitable(database):
            database = await database
        record = await _SESSIONS.bound(self._service, database)
        if not self._ready:
            await make_store_indexes(
                record.get_pymongo_collection(database),
                _indexes(),
                what="the container notebook sessions",
                name=f"{self._service}_container_sessions",
            )
            self._ready = True
        return record, database

    async def _rows(self) -> Any:
        record, database = await self._bound()
        return record.get_pymongo_collection(database)

    async def claim(
        self,
        session_id: str,
        owner: str | None,
        notebook: str,
        *,
        runner: str = "",
    ) -> None:
        """Record an active session; raises DuplicateKeyError if another pod
        already holds an active session for ``(owner, notebook)``."""
        record, _ = await self._bound()
        now = self._clock()
        await record(
            session_id=session_id,
            owner=owner,
            notebook=notebook,
            runner=runner,
            active=True,
            updated=now,
            expires=now + self._ttl,
        ).insert()

    async def find_active(
        self, owner: str | None, notebook: str
    ) -> ContainerSessionRow | None:
        """Return the active, unexpired session row for ``(owner, notebook)``."""
        rows = await self._rows()
        now = self._clock()
        row = await rows.find_one(
            {
                "owner": owner,
                "notebook": notebook,
                "active": True,
                "expires": {"$gt": now},
            }
        )
        if row is None:
            return None
        return ContainerSessionRow(
            session_id=str(row["session_id"]),
            owner=row.get("owner"),
            notebook=str(row["notebook"]),
            runner=str(row.get("runner", "")),
        )

    async def lookup(self, session_id: str) -> tuple[str | None, str] | None:
        """Return ``(owner, notebook)`` for ``session_id`` (active or recently stopped)."""
        rows = await self._rows()
        row = await rows.find_one({"session_id": session_id})
        if row is None:
            return None
        return row.get("owner"), str(row["notebook"])

    async def touch(self, session_id: str) -> None:
        """Extend the TTL of an active session row (called on lease renewal)."""
        rows = await self._rows()
        now = self._clock()
        await rows.update_one(
            {
                "session_id": session_id,
                "active": True,
            },
            {"$set": {"updated": now, "expires": now + self._ttl}},
        )

    async def mark_stopped(self, session_id: str) -> None:
        """Mark a session inactive so ``(owner, notebook)`` can restart while
        retaining attribution briefly for delayed stop events."""
        rows = await self._rows()
        now = self._clock()
        await rows.update_one(
            {"session_id": session_id},
            {
                "$set": {
                    "active": False,
                    "updated": now,
                    "expires": now + self._stopped_grace,
                }
            },
        )

    async def mark_owner_stopped(self, owner: str | None) -> None:
        """Mark all active sessions of ``owner`` inactive (called on sign-out)."""
        rows = await self._rows()
        now = self._clock()
        await rows.update_many(
            {
                "owner": owner,
                "active": True,
            },
            {
                "$set": {
                    "active": False,
                    "updated": now,
                    "expires": now + self._stopped_grace,
                }
            },
        )
