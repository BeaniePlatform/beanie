"""Atomic MongoDB lease/lock for serializing concurrent migration runs."""

import asyncio
import contextlib
import logging
import math
import os
import platform
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie.exceptions import MigrationError

logger = logging.getLogger(__name__)

LOCK_COLLECTION = "_beanie_migrations_lock"
LOCK_ID = "migration_run"
DEFAULT_LEASE_SECONDS = 60.0
_MIN_HEARTBEAT_INTERVAL = 0.05


def _make_owner() -> str:
    """Unique human-readable owner identifier for a single migration run."""
    host = platform.node() or "unknown"
    return f"{host}:{os.getpid()}:{uuid4().hex[:12]}"


class MigrationLease:
    """Single-document MongoDB lease that serializes migration runs.

    Works on both replica sets and standalone servers, with or without
    transactions. Uses MongoDB server time (`$$NOW` and `$dateAdd`) so
    acquisition, heartbeat renewal, and stale-lease takeover do not depend
    on client clock alignment.
    """

    def __init__(
        self,
        database: AsyncDatabase[Any],
        *,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
    ) -> None:
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, int | float)
            or not math.isfinite(lease_seconds)
            or lease_seconds <= 0
        ):
            raise MigrationError(
                f"lease_seconds must be a positive finite number, got {lease_seconds!r}",
                hint="Pass a positive number of seconds for lease_seconds, for example `60.0`.",
            )
        self.database = database
        self.lease_seconds = float(lease_seconds)
        self.owner = _make_owner()
        self._collection = database[LOCK_COLLECTION]
        self._held = False

    async def _try_claim(self) -> bool:
        """Atomically claim the lease if it is absent or expired."""
        with contextlib.suppress(DuplicateKeyError):
            await self._collection.update_one(
                {"_id": LOCK_ID},
                {
                    "$setOnInsert": {
                        "owner": None,
                        "expires_at": datetime(1970, 1, 1, tzinfo=UTC),
                    }
                },
                upsert=True,
            )
        lease_ms = max(1, int(self.lease_seconds * 1000))
        taken = await self._collection.find_one_and_update(
            {
                "_id": LOCK_ID,
                "$expr": {
                    "$or": [
                        {"$eq": ["$owner", self.owner]},
                        {"$lte": ["$expires_at", "$$NOW"]},
                    ]
                },
            },
            [
                {
                    "$set": {
                        "owner": self.owner,
                        "expires_at": {
                            "$dateAdd": {
                                "startDate": "$$NOW",
                                "unit": "millisecond",
                                "amount": lease_ms,
                            }
                        },
                    }
                }
            ],
            return_document=ReturnDocument.AFTER,
        )
        return taken is not None

    async def acquire(self) -> None:
        """Claim the migration lease or fail fast with `MigrationError`."""
        if await self._try_claim():
            self._held = True
            return
        current = await self._collection.find_one({"_id": LOCK_ID})
        holder = (
            str(current["owner"])
            if current is not None and current.get("owner")
            else "another process"
        )
        raise MigrationError(
            f"Another migration run is already in progress on database "
            f"'{self.database.name}' (lease '{LOCK_ID}' in "
            f"'{LOCK_COLLECTION}' is held by {holder}).",
            hint="Wait for the active migration run to finish, or wait for "
            f"its lease to expire (up to {self.lease_seconds:g}s if the "
            "previous process crashed) and try again.",
        )

    async def renew(self) -> bool:
        """Extend the lease expiration only if this instance still owns it."""
        lease_ms = max(1, int(self.lease_seconds * 1000))
        renewed = await self._collection.find_one_and_update(
            {"_id": LOCK_ID, "owner": self.owner},
            [
                {
                    "$set": {
                        "expires_at": {
                            "$dateAdd": {
                                "startDate": "$$NOW",
                                "unit": "millisecond",
                                "amount": lease_ms,
                            }
                        }
                    }
                }
            ],
            return_document=ReturnDocument.AFTER,
        )
        return renewed is not None

    async def _heartbeat(self) -> None:
        """Periodically renew the lease while the migration run is active."""
        interval = max(_MIN_HEARTBEAT_INTERVAL, self.lease_seconds / 3.0)
        while True:
            await asyncio.sleep(interval)
            try:
                renewed = await self.renew()
            except PyMongoError as exc:
                logger.warning(
                    "Migration lease heartbeat failed (%s: %s); will retry",
                    type(exc).__name__,
                    exc,
                )
                continue
            if not renewed:
                logger.warning(
                    "Migration lease '%s' is no longer owned by %s; "
                    "stopping heartbeat",
                    LOCK_ID,
                    self.owner,
                )
                return

    async def release(self) -> None:
        """Delete the lease document only if this instance still owns it."""
        if not self._held:
            return
        self._held = False
        await self._collection.delete_one(
            {"_id": LOCK_ID, "owner": self.owner}
        )

    @asynccontextmanager
    async def hold(self) -> AsyncIterator["MigrationLease"]:
        """Acquire the lease, keep it alive with a heartbeat, and release on exit."""
        await self.acquire()
        heartbeat_task = asyncio.create_task(self._heartbeat())
        try:
            yield self
        finally:
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task
            try:
                await asyncio.shield(self.release())
            except PyMongoError:
                logger.exception("Migration lease could not be released")
