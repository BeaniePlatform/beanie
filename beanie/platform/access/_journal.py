"""
The journal: who changed what, kept in `<service_collection>_journal`, one
Beanie Document for each entry. It is written by the data service for every
product (the panel, the MCP, the assistant), so it lives in
`beanie.platform.access`.

An entry is written BEFORE a change, as pending, and closed when the change
is done or has failed. If the entry cannot be written the change is not made:
a database user without the right to write the service collection cannot
edit through the panel. The collection and its indexes are made by the first
entry, never by looking at anything.

Entries about people, rights and the history itself are `security` entries:
they have no expiry and `history retain` never changes them.
"""

from __future__ import annotations

import datetime as dt
import logging
from abc import abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol

from bson import ObjectId
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from pymongo import IndexModel
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from beanie import Document
from beanie._modes import Keep
from beanie._odm.service_records import ServiceRecords
from beanie._odm.utils.error_text import database_error_text
from beanie._time import utcnow
from beanie.exceptions._access import AccessError
from beanie.exceptions._admin import JournalError
from beanie.platform.access._accounts import MAX_SPAN_DAYS, SERVICE_COLLECTION
from beanie.platform.introspection._inspector import scrub

MAX_IDS = 1000
DEFAULT_TTL = dt.timedelta(days=365)
EXPIRY_INDEX = "journal_expiry"
SECURITY_INDEX = "journal_security_newest"


HistoryTtl = (
    Annotated[
        dt.timedelta,
        Field(gt=dt.timedelta(0), le=dt.timedelta(days=MAX_SPAN_DAYS)),
    ]
    | Keep
)
_TTL_ADAPTER: TypeAdapter[HistoryTtl] = TypeAdapter(HistoryTtl)
_TTL_HINT = (
    'Use an ISO 8601 duration such as "P365D" or "P12W", '
    'or "forever" to keep the journal without expiry.'
)

# how the limit is said in the messages of every place that checks a span
LIMIT_TEXT = f"at most {MAX_SPAN_DAYS} days"
_LIMIT_HINT = (
    f'Use at most "P{MAX_SPAN_DAYS}D", or "forever" to keep the journal '
    "without expiry."
)

_log = logging.getLogger("beanie.platform.access")


def parse_toml_ttl(value: object, *, label: str = "history_ttl") -> HistoryTtl:
    """Parse a TOML/CLI `history_ttl` string via Pydantic (`P365D` or `forever`)."""
    if not isinstance(value, str):
        raise AccessError(f"{label} must be text.", hint=_TTL_HINT)
    try:
        return _TTL_ADAPTER.validate_python(value)
    except ValidationError as error:
        if over_the_limit(error):
            raise AccessError(
                f"{label} {value!r} is longer than {MAX_SPAN_DAYS} days.",
                hint=_LIMIT_HINT,
            ) from error
        raise AccessError(
            f"{label} {value!r} is not a valid duration.",
            hint=_TTL_HINT,
        ) from error


def over_the_limit(error: ValidationError) -> bool:
    """Whether the error of a `HistoryTtl` is a span longer than the limit."""
    return any(e["type"] == "less_than_equal" for e in error.errors())


def check_ttl(value: object) -> HistoryTtl:
    """The value if it is a `HistoryTtl` (a timedelta in the limits or
    `Keep.FOREVER`, nothing converted from text or numbers), else pydantic's
    `ValidationError`. The one rule behind the settings and the models."""
    return _TTL_ADAPTER.validate_python(value, strict=True)


# a per collection answer: a span, Keep.FOREVER, or None (use the global value)
TtlOf = Callable[[str], "HistoryTtl | None"]


def expiry_of(
    ttl: HistoryTtl | None,
    ttl_of: TtlOf | None,
    collection: str,
    at: dt.datetime,
) -> dt.datetime | None:
    """When an entry about `collection` made at `at` runs out: the span of the
    collection, else the span of the journal; None when it is kept for good."""
    own = ttl_of(collection) if ttl_of else None
    if own is Keep.FOREVER:
        return None
    if isinstance(own, dt.timedelta):
        return at + own
    return at + ttl if isinstance(ttl, dt.timedelta) else None


Status = Literal[
    "pending", "done", "failed", "failed_partial_unknown", "interrupted"
]
# the longest text an entry keeps for a person, a door, a name and an error
NAME_CHARS = 256
_UNKNOWN_TIME = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
ERROR_CHARS = 2000


class JournalEntry(BaseModel):
    """One entry of the journal: who changed what, through which door, and
    how it ended. An entry about people, rights or the history itself is a
    `security` entry: it has no expiry and `history retain` never changes it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    at: dt.datetime
    action: str = Field(max_length=NAME_CHARS)
    collection: str = Field(max_length=NAME_CHARS)
    user: str | None = Field(default=None, max_length=NAME_CHARS)
    via: str = Field(default="panel", max_length=NAME_CHARS)
    # the NAME of the token, never the secret
    token: str | None = Field(default=None, max_length=NAME_CHARS)
    doc_ids: list[Any] = Field(default_factory=list, max_length=MAX_IDS)
    doc_total: int = 0
    detail: dict[str, Any] = Field(default_factory=dict)
    status: Status = "pending"
    affected: int | None = None
    error: str | None = Field(default=None, max_length=ERROR_CHARS)
    closed: dt.datetime | None = None
    expires_at: dt.datetime | None = None
    security: bool = False

    def damaged_row(self) -> str | None:
        """The id of the stored row when it was not readable as an entry
        (see `DamagedEntry`), else None."""
        return None


class DamagedEntry(JournalEntry):
    """A stored row that is not an entry (a missing or unknown field, a null
    where text is needed). It is read as one flagged line: only its id is
    known and kept, the other fields are placeholders that no page shows."""

    row_id: str

    def damaged_row(self) -> str | None:
        return self.row_id


def journal_collection(service: str) -> str:
    """The collection of the journal of a service collection name."""
    return f"{service}_journal"


def _lookup_indexes() -> list[IndexModel]:
    """The indexes of the reads: the history of a document, and the newest
    security entries."""
    return [
        IndexModel(
            [("collection", 1), ("doc_ids", 1), ("at", -1)],
            partialFilterExpression={"security": False},
            name="journal_by_document",
        ),
        IndexModel(
            [("at", -1), ("_id", -1)],
            partialFilterExpression={"security": True},
            name=SECURITY_INDEX,
        ),
    ]


def _expiry_index() -> IndexModel:
    return IndexModel(
        [("expires_at", 1)],
        expireAfterSeconds=0,
        partialFilterExpression={"security": False},
        name=EXPIRY_INDEX,
    )


class JournalRow(JournalEntry, Document):
    """The stored entry, written once by `begin`; the class of a service
    collection adds its collection name. It is not frozen: the insert sets
    its id."""

    model_config = ConfigDict(frozen=False)


def _make_record(service: str) -> type[JournalRow]:
    """The Document of the journal of one service collection."""

    class JournalRecord(JournalRow):
        class Settings:
            name = journal_collection(service)
            # what the collection has, for the reader of the model: binding
            # runs with skip_indexes, so `Journal` makes these by hand from
            # the same two functions (lookups on the first entry, the expiry
            # only when an entry can expire)
            indexes = [*_lookup_indexes(), _expiry_index()]

    return JournalRecord


_JOURNALS = ServiceRecords(
    "beanie/platform/access/_journal.py:_JOURNALS", _make_record
)


def new_entry(
    *,
    now: dt.datetime,
    ttl: HistoryTtl | None,
    ttl_of: TtlOf | None,
    action: str,
    collection: str,
    doc_ids: Sequence[Any],
    detail: Mapping[str, Any],
    user: str | None,
    via: str,
    token: str | None,
    security: bool,
) -> dict[str, Any]:
    """The fields of the pending entry of a change, the same in every
    journal."""
    return {
        "security": security,
        "at": now,
        "user": user,
        "via": via,
        "token": token,
        "action": action,
        "collection": collection,
        "doc_ids": list(doc_ids[:MAX_IDS]),
        "doc_total": len(doc_ids),
        "detail": dict(detail),
        "status": "pending",
        "expires_at": None
        if security
        else expiry_of(ttl, ttl_of, collection, now),
    }


def closing_of(
    *,
    ok: bool,
    affected: int | None,
    error: str | None,
    doc_ids: Sequence[Any] | None,
    status: str | None,
    note: str | None,
    now: dt.datetime,
) -> dict[str, Any]:
    """What closing an entry sets, the same in every journal."""
    closing: dict[str, Any] = {
        "status": status or ("done" if ok else "failed"),
        "affected": affected,
        "error": None if error is None else error[:ERROR_CHARS],
        "closed": now,
    }
    if doc_ids is not None:
        closing["doc_ids"] = list(doc_ids[:MAX_IDS])
        closing["doc_total"] = len(doc_ids)
    if note is not None:
        closing["detail.note"] = note
    return closing


class JournalStore(Protocol):
    """Where the entries are kept: the database (`Journal`) or, in the local
    run, the memory of the process (`MemoryJournal`)."""

    @abstractmethod
    async def begin(
        self,
        *,
        action: str,
        collection: str,
        doc_ids: Sequence[Any],
        detail: Mapping[str, Any],
        user: str | None = None,
        via: str = "panel",
        token: str | None = None,
        security: bool = False,
    ) -> Any:
        """Write the entry of a change that is about to happen."""

    @abstractmethod
    async def finish(
        self,
        entry_id: Any,
        *,
        ok: bool,
        affected: int | None,
        error: str | None = None,
        doc_ids: Sequence[Any] | None = None,
        status: str | None = None,
        note: str | None = None,
    ) -> None:
        """Close an entry."""

    @abstractmethod
    async def entries(
        self, collection: str, doc_id: Any, *, limit: int = 50
    ) -> list[JournalEntry]:
        """The entries of one document, newest first."""

    @abstractmethod
    async def security_entries(
        self, *, limit: int = 200
    ) -> list[JournalEntry]:
        """The `security` entries, newest first."""


class Journal:
    def __init__(
        self,
        database: AsyncDatabase[Any],
        collection: str = SERVICE_COLLECTION,
        *,
        ttl: HistoryTtl | None = None,
        ttl_of: TtlOf | None = None,
    ) -> None:
        self._database = database
        self._service = collection
        self._lookup_ready = False
        self._expiry_ready = False
        self._warned = False
        self._ttl = ttl
        self._ttl_of = ttl_of

    @property
    def collection_name(self) -> str:
        return journal_collection(self._service)

    async def record(self) -> type[JournalRow]:
        """The Document of this journal, bound to its database (no
        collection and no index is made by it)."""
        return await _JOURNALS.bound(self._service, self._database)

    def _expires(self) -> bool:
        """Whether an entry of this journal can get an expiry."""
        return isinstance(self._ttl, dt.timedelta) or self._ttl_of is not None

    async def _make_expiry_index(self) -> None:
        record = await self.record()
        await record.get_pymongo_collection(self._database).create_indexes(
            [_expiry_index()]
        )
        self._expiry_ready = True

    async def ensure_expiry_index(self) -> None:
        """Make the index that removes the entries that have run out, or
        say why it cannot be made: for the one caller that promises a
        deletion (`history retain`), a silent failure would be a lie."""
        if self._expiry_ready:
            return
        try:
            await self._make_expiry_index()
        except PyMongoError as error:
            raise JournalError(
                "the entries cannot be set to expire: "
                + database_error_text(error),
                hint="The database user needs the right to create indexes "
                f"on {self.collection_name}, or make the index "
                f"{EXPIRY_INDEX} by hand.",
            ) from error

    async def _ensure(self) -> type[JournalRow]:
        record = await self.record()
        if not self._lookup_ready:
            # one command: the history of a document, and the newest security
            # entries
            await record.get_pymongo_collection(self._database).create_indexes(
                _lookup_indexes()
            )
            self._lookup_ready = True
        if self._expiry_ready or not self._expires():
            return record
        try:
            await self._make_expiry_index()
        except PyMongoError as error:
            if self._warned:
                return record
            self._warned = True
            _log.warning(
                "the journal entries will not expire: the index %s cannot "
                "be made (%s). Give the database user the right to create "
                "indexes on %s, or make the index by hand.",
                EXPIRY_INDEX,
                scrub(str(error)),
                self.collection_name,
            )
        return record

    async def begin(
        self,
        *,
        action: str,
        collection: str,
        doc_ids: Sequence[Any],
        detail: Mapping[str, Any],
        user: str | None = None,
        via: str = "panel",
        token: str | None = None,
        security: bool = False,
    ) -> Any:
        """
        Write the entry for a change that is about to happen: who (`user`),
        through which door (`via`: panel, mcp, assistant, notebook) and with
        which token (its NAME, never the secret). A `security` entry (a
        decision about people or rights, or about the history itself) never
        expires.
        """
        fields = new_entry(
            now=utcnow(),
            ttl=self._ttl,
            ttl_of=self._ttl_of,
            action=action,
            collection=collection,
            doc_ids=doc_ids,
            detail=detail,
            user=user,
            via=via,
            token=token,
            security=security,
        )
        try:
            record = await self._ensure()
            row = record(**fields)
            await row.insert()
        except PyMongoError as error:
            raise JournalError(
                "the edit log cannot be written, so nothing was changed: "
                + database_error_text(error),
                hint="The database user needs the right to write the "
                f"collection {self.collection_name}.",
            ) from error
        return row.id

    async def finish(
        self,
        entry_id: Any,
        *,
        ok: bool,
        affected: int | None,
        error: str | None = None,
        doc_ids: Sequence[Any] | None = None,
        status: str | None = None,
        note: str | None = None,
    ) -> None:
        """
        Close an entry. A failure here is not allowed to undo the change.
        `affected` is None when nobody knows how many documents changed (an
        action of the host that reports no count).
        `doc_ids` are the ids of the documents when they are only known after
        the change (an insert).
        """
        closing = closing_of(
            ok=ok,
            affected=affected,
            error=error,
            doc_ids=doc_ids,
            status=status,
            note=note,
            now=utcnow(),
        )
        try:
            record = await self.record()
            await record.find({"_id": entry_id}).update({"$set": closing})
        except PyMongoError as problem:
            _log.warning(
                "the journal entry %s could not be closed, it stays "
                "pending: %s",
                entry_id,
                scrub(str(problem)),
            )

    async def entries(
        self, collection: str, doc_id: Any, *, limit: int = 50
    ) -> list[JournalEntry]:
        """The entries of one document, newest first. A history that cannot
        be read is an error: an empty list would say "nothing changed"."""
        return await self._newest(
            {"security": False, "collection": collection, "doc_ids": doc_id},
            limit,
        )

    async def security_entries(
        self, *, limit: int = 200
    ) -> list[JournalEntry]:
        """The `security` entries (people, rights and the history itself),
        newest first. They never expire, so the oldest may be years old."""
        return await self._newest({"security": True}, limit)

    async def _newest(
        self, wanted: Mapping[str, Any], limit: int
    ) -> list[JournalEntry]:
        try:
            record = await self.record()
            rows = [
                row
                async for row in record.get_pymongo_collection(self._database)
                .find(wanted)
                .sort([("at", -1), ("_id", -1)])
                .limit(limit)
            ]
        except PyMongoError as error:
            raise JournalError(
                "the history cannot be read: " + database_error_text(error),
                hint="The database user needs the right to read the "
                f"collection {self.collection_name}.",
            ) from error
        found: list[JournalEntry] = []
        for row in rows:
            row_id = row.pop("_id", None)
            try:
                found.append(JournalEntry.model_validate(row))
            except ValidationError:
                found.append(
                    DamagedEntry(
                        at=_UNKNOWN_TIME,
                        action="",
                        collection="",
                        status="failed",
                        row_id=str(row_id),
                    )
                )
        damaged = [e.row_id for e in found if isinstance(e, DamagedEntry)]
        if damaged:
            _log.warning(
                "the journal %s holds %d damaged rows, shown as such: %s",
                self.collection_name,
                len(damaged),
                ", ".join(damaged),
            )
        return found


class MemoryJournal:
    """The journal of the local run: the same entries, kept in the memory of
    the process (it only holds entries it built itself, so it never returns a
    `DamagedEntry`). Nothing is written to the database and a restart loses them.
    An entry runs out as in the database, and the oldest go when more than
    `capacity` are kept."""

    def __init__(
        self,
        *,
        ttl: HistoryTtl | None = None,
        ttl_of: TtlOf | None = None,
        clock: Callable[[], dt.datetime] = utcnow,
        capacity: int,
    ) -> None:
        self._ttl = ttl
        self._ttl_of = ttl_of
        self._clock = clock
        self._capacity = capacity
        self._rows: dict[ObjectId, JournalEntry] = {}

    def _alive(self) -> list[tuple[ObjectId, JournalEntry]]:
        """The entries that have not run out (the others go)."""
        now = self._clock()
        for key, row in list(self._rows.items()):
            if row.expires_at is not None and row.expires_at <= now:
                del self._rows[key]
        return list(self._rows.items())

    async def begin(
        self,
        *,
        action: str,
        collection: str,
        doc_ids: Sequence[Any],
        detail: Mapping[str, Any],
        user: str | None = None,
        via: str = "panel",
        token: str | None = None,
        security: bool = False,
    ) -> Any:
        fields = new_entry(
            now=self._clock(),
            ttl=self._ttl,
            ttl_of=self._ttl_of,
            action=action,
            collection=collection,
            doc_ids=doc_ids,
            detail=detail,
            user=user,
            via=via,
            token=token,
            security=security,
        )
        entry_id = ObjectId()
        self._alive()
        self._rows[entry_id] = JournalEntry(**fields)
        while len(self._rows) > self._capacity:
            del self._rows[next(iter(self._rows))]
        return entry_id

    async def finish(
        self,
        entry_id: Any,
        *,
        ok: bool,
        affected: int | None,
        error: str | None = None,
        doc_ids: Sequence[Any] | None = None,
        status: str | None = None,
        note: str | None = None,
    ) -> None:
        row = self._rows.get(entry_id)
        if row is None:
            return
        closing = closing_of(
            ok=ok,
            affected=affected,
            error=error,
            doc_ids=doc_ids,
            status=status,
            note=note,
            now=self._clock(),
        )
        note_text = closing.pop("detail.note", None)
        if note_text is not None:
            closing["detail"] = {**row.detail, "note": note_text}
        self._rows[entry_id] = row.model_copy(update=closing)

    async def entries(
        self, collection: str, doc_id: Any, *, limit: int = 50
    ) -> list[JournalEntry]:
        return self._newest(
            lambda row: (
                not row.security
                and row.collection == collection
                and doc_id in row.doc_ids
            ),
            limit,
        )

    async def security_entries(
        self, *, limit: int = 200
    ) -> list[JournalEntry]:
        return self._newest(lambda row: row.security, limit)

    def _newest(
        self, wanted: Callable[[JournalEntry], bool], limit: int
    ) -> list[JournalEntry]:
        found = [(key, row) for key, row in self._alive() if wanted(row)]
        found.sort(key=lambda item: (item[1].at, item[0]), reverse=True)
        return [row.model_copy(deep=True) for _, row in found[:limit]]


@dataclass(frozen=True, slots=True)
class Actor:
    """Through which door a write comes, and with which token (its name)."""

    via: str = "panel"
    token: str | None = None
