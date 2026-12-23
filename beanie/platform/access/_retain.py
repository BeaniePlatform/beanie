"""
`history retain`: apply a retention value to the journal entries that are
already written. A changed `history_ttl` only reaches NEW
entries; this is the one explicit way to reach the old ones. It can delete
history, so it counts first, asks, writes its own journal entry before it
changes anything, makes the expiry index when the database has none, and works
in batches that a second run can finish. Its own entry and the entries about
people and rights are `security` entries: it never changes them.

It is run by an operator at a terminal. Nothing in the panel or the MCP
server calls it.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie._time import utcnow
from beanie.exceptions._access import AccessError
from beanie.fields import PydanticObjectId
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._audited import describe_error
from beanie.platform.access._journal import Journal


class EntryId(BaseModel):
    """What the run reads of an entry it stamps: its id."""

    id: PydanticObjectId = Field(alias="_id")


BATCH = 2000
ACTION = "history_retain"


@dataclass
class RetainReport:
    """What a run found (and, unless it was a dry run, did)."""

    matched: int = 0
    stamped: int = 0
    unchanged: int = 0
    skipped: int = 0
    delete_now: int = 0
    skipped_collections: list[str] = field(default_factory=list)
    dry_run: bool = False


def _millis(ttl: dt.timedelta) -> int:
    return int(ttl.total_seconds() * 1000)


def _needs_change(
    ttl: dt.timedelta | None, only_missing: bool
) -> dict[str, Any]:
    """The entries the stamping would change."""
    if ttl is None:
        return {"expires_at": {"$ne": None}}
    if only_missing:
        return {"expires_at": None}
    return {
        "$expr": {
            "$ne": [
                {"$ifNull": ["$expires_at", None]},
                {"$add": ["$at", _millis(ttl)]},
            ]
        }
    }


async def retain(
    database: AsyncDatabase[Any],
    ttl: dt.timedelta | None,
    *,
    service_collection: str = SERVICE_COLLECTION,
    collections: Sequence[str] = (),
    own: Collection[str] = (),
    only_missing: bool = False,
    dry_run: bool = False,
    confirm: Callable[[int], bool] | None = None,
    operator: str | None = None,
) -> RetainReport:
    """
    Set `expires_at = at + ttl` on the selected entries (`ttl` None removes
    it). Without `collections` the entries of the collections in `own` (the
    models with a value of their own) are left alone and counted as skipped.
    `confirm(n)` is asked when `n` entries would be deleted at once; with no
    `confirm` the run is refused in that case.
    """
    journal = Journal(database, service_collection)
    store = await journal.record()
    base: dict[str, Any] = {"security": False, "at": {"$type": "date"}}
    if collections:
        selected = {**base, "collection": {"$in": list(collections)}}
        skipped_names: list[str] = []
        skipped = 0
    else:
        selected = {**base, "collection": {"$nin": list(own)}} if own else base
        skipped_names = sorted(own)
        skipped = (
            await store.find(
                {**base, "collection": {"$in": list(own)}}
            ).count()
            if own
            else 0
        )
    change = {**selected, **_needs_change(ttl, only_missing)}
    report = RetainReport(
        matched=await store.find(selected).count(),
        stamped=await store.find(change).count(),
        skipped=skipped,
        skipped_collections=skipped_names,
        dry_run=dry_run,
    )
    report.unchanged = report.matched - report.stamped
    if ttl is not None:
        limit = utcnow() - ttl
        report.delete_now = await store.find(
            {**change, "at": {"$lt": limit}}
        ).count()
    if dry_run:
        return report
    if report.delete_now and (
        confirm is None or not confirm(report.delete_now)
    ):
        raise AccessError(
            f"{report.delete_now} entries are older than the new value and "
            "would be deleted by the database within about a minute. "
            "Nothing was changed.",
            hint="Run it at a terminal and type the number, or add --yes, "
            "or look first with --dry-run.",
        )
    entry = await journal.begin(
        action=ACTION,
        collection="(journal)",
        doc_ids=[],
        detail={
            "ttl": None if ttl is None else f"{ttl.days}d",
            "collections": list(collections),
            "only_missing": only_missing,
            "matched": report.matched,
            "stamped": report.stamped,
            "unchanged": report.unchanged,
            "skipped": report.skipped,
            "skipped_collections": report.skipped_collections,
            "delete_now": report.delete_now,
        },
        user=operator,
        via="cli",
        security=True,
    )
    done = 0
    update: Any = (
        {"$set": {"expires_at": None}}
        if ttl is None
        else [{"$set": {"expires_at": {"$add": ["$at", _millis(ttl)]}}}]
    )
    try:
        if ttl is not None:
            await journal.ensure_expiry_index()
        while True:
            rows = (
                await store.find({**change, "_id": {"$ne": entry}})
                .project(EntryId)
                .limit(BATCH)
                .to_list()
            )
            if not rows:
                break
            await store.find({"_id": {"$in": [r.id for r in rows]}}).update(
                update
            )
            done += len(rows)
    except BaseException as error:
        await journal.finish(
            entry,
            ok=False,
            affected=done,
            error=describe_error(error)
            if isinstance(error, Exception)
            else type(error).__name__,
        )
        raise
    await journal.finish(entry, ok=True, affected=done)
    return report
