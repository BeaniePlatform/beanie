"""
Where the chats of the assistant are kept.

`ChatStore` is the one contract: a person has several chats, picks one,
drops one, or clears them all, and a chat is forgotten after a time to live
without use. Two stores keep it:

- `MemoryChatStore` for the local run: one person on their own machine, and
  nothing is written to the database.
- `MongoChatStore` for a server or an embedded run: a Beanie document in
  `<service_collection>_chats`, one row for each chat, the owner is the
  person (their user id). Every process of the panel sees the same rows. A
  row is removed by a TTL index when its time is up.

A request that runs on a chat marks it as running (`working`), so a second
request on any process is told to wait. The mark is a lease that runs out, so
a process that died does not keep the chat busy for good. The rows have a
revision: two processes that write the same chat at the same time cannot both
win.
"""

from __future__ import annotations

import datetime as dt
from abc import abstractmethod
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any, Protocol

from bson import ObjectId
from pydantic import Field
from pymongo import IndexModel
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from beanie import Document
from beanie._odm.service_records import ServiceRecords
from beanie._time import as_utc, utcnow
from beanie.exceptions import (
    AccessError,
    AssistantError,
    DocumentNotFoundError,
    RevisionConflictError,
)
from beanie.platform.admin._assistant import (
    Chat,
    Pending,
    Turn,
    history_from_json,
    history_to_json,
)

# a request on a chat is given this long; the assistant stops a run earlier
LEASE = dt.timedelta(minutes=10)
# the chats one person has: when they make one more, the oldest idle one goes
MAX_CHATS = 20
EXPIRY_INDEX = "chat_expiry"
OWNER_INDEX = "chat_by_owner"

Owner = str | None  # the person; None in the local run (one person)


@dataclass(frozen=True, slots=True)
class ChatSummary:
    """One line of the list of chats of a person."""

    id: str
    title: str
    touched: dt.datetime
    waiting: bool


class ChatStore(Protocol):
    """The chats of the people. Every call names the owner, and a chat of
    another person is never found."""

    ttl: dt.timedelta
    # where the chats are, in words for the panel
    kept: str

    @abstractmethod
    def now(self) -> dt.datetime:
        """The time of the store (the clock it was given)."""

    @abstractmethod
    async def sessions(self, owner: Owner) -> list[ChatSummary]:
        """The chats of the person, the one used last first."""

    @abstractmethod
    async def get(self, owner: Owner, chat_id: str | None) -> Chat | None:
        """The chat with this id, or the one used last when `chat_id` is
        None; None when there is no such chat (it ran out, was dropped, or
        belongs to someone else)."""

    @abstractmethod
    async def save(self, owner: Owner, chat: Chat) -> None:
        """Keep the chat and renew its time to live."""

    @abstractmethod
    async def drop(self, owner: Owner, chat_id: str) -> bool:
        """Remove one chat; False when it is not there or a request runs on
        it."""

    @abstractmethod
    async def clear(self, owner: Owner) -> int:
        """Remove every chat of the person that no request runs on; how many
        went."""


def _busy() -> AssistantError:
    return AssistantError(
        "the assistant is still working on this chat: wait for the answer",
        hint="Wait for the answer, then ask again.",
    )


def _changed() -> AssistantError:
    return AssistantError(
        "this chat was changed somewhere else",
        hint="Open the chat again and repeat what you did.",
    )


@asynccontextmanager
async def working(
    store: ChatStore, owner: Owner, chat: Chat
) -> AsyncIterator[None]:
    """A request runs on the chat: it is marked busy while the body runs,
    and saved when the body ends. A second request meanwhile, on this process
    or on another, is refused. The mark is taken with a write that checks the
    revision of the row, so two requests cannot both take it."""
    now = store.now()
    if chat.busy(now):
        raise _busy()
    chat.running = now + LEASE
    try:
        await store.save(owner, chat)
    except RevisionConflictError as error:
        chat.running = None
        raise _busy() from error
    try:
        yield
    except BaseException:
        # the error of the request is the one that is told: a chat that
        # changed meanwhile must not hide it
        chat.running = None
        with suppress(RevisionConflictError):
            await store.save(owner, chat)
        raise
    chat.running = None
    try:
        await store.save(owner, chat)
    except RevisionConflictError as error:
        raise _changed() from error


async def keep(store: ChatStore, owner: Owner, chat: Chat) -> None:
    """Save the chat outside a request (a mode or a new chat): a change made
    on another process meanwhile is told to the person, not overwritten."""
    try:
        await store.save(owner, chat)
    except RevisionConflictError as error:
        raise _changed() from error


def _summary(chat: Chat) -> ChatSummary:
    return ChatSummary(chat.id, chat.title, chat.touched, chat.waiting)


class MemoryChatStore:
    """The chats of the local run, in memory."""

    def __init__(
        self,
        *,
        ttl: dt.timedelta,
        clock: Callable[[], dt.datetime] = utcnow,
    ) -> None:
        self.ttl = ttl
        self.kept = "in the memory of this panel only, never in the database"
        self._clock = clock
        self._chats: dict[Owner, dict[str, Chat]] = {}

    def now(self) -> dt.datetime:
        return self._clock()

    def _alive(self, owner: Owner) -> dict[str, Chat]:
        """The chats of the person that are not over yet (the others go)."""
        now = self._clock()
        mine = self._chats.setdefault(owner, {})
        for key, chat in list(mine.items()):
            if chat.touched + self.ttl <= now:
                del mine[key]
        return mine

    async def sessions(self, owner: Owner) -> list[ChatSummary]:
        found = sorted(
            self._alive(owner).values(),
            key=lambda c: c.touched,
            reverse=True,
        )
        return [_summary(chat) for chat in found]

    async def get(self, owner: Owner, chat_id: str | None) -> Chat | None:
        mine = self._alive(owner)
        if chat_id is not None:
            return mine.get(chat_id)
        return max(mine.values(), key=lambda c: c.touched, default=None)

    async def save(self, owner: Owner, chat: Chat) -> None:
        chat.touched = self._clock()
        mine = self._alive(owner)
        mine[chat.id] = chat
        idle = sorted(
            (c for c in mine.values() if c.id != chat.id),
            key=lambda c: c.touched,
        )
        while len(mine) > MAX_CHATS and idle:
            del mine[idle.pop(0).id]

    async def drop(self, owner: Owner, chat_id: str) -> bool:
        chat = self._alive(owner).get(chat_id)
        if chat is None or chat.busy(self._clock()):
            return False
        del self._chats[owner][chat_id]
        return True

    async def clear(self, owner: Owner) -> int:
        mine = self._alive(owner)
        now = self._clock()
        gone = [key for key, chat in mine.items() if not chat.busy(now)]
        for key in gone:
            del mine[key]
        return len(gone)


# ---------------------------------------------------------------- the rows


def _make_record(service: str) -> type[Document]:
    """The document of the chats of one service collection."""

    class ChatRecord(Document):
        owner: str
        title: str = ""
        provider: str | None = None
        model: str | None = None
        mode: str
        turns: list[Turn] = Field(default_factory=list)
        # the messages of the model as JSON text: their keys are free text
        # (a filter has `$` names), which a document would not hold
        history: str = "[]"
        approvals: list[Pending] = Field(default_factory=list)
        verdicts: dict[str, bool] = Field(default_factory=dict)
        running: dt.datetime | None = None
        created: dt.datetime
        touched: dt.datetime
        expires: dt.datetime

        class Settings:
            name = f"{service}_chats"
            use_revision = True
            indexes = [
                IndexModel([("owner", 1), ("touched", -1)], name=OWNER_INDEX),
                IndexModel(
                    [("expires", 1)], name=EXPIRY_INDEX, expireAfterSeconds=0
                ),
            ]

    return ChatRecord


_CHATS = ServiceRecords(
    "beanie/platform/admin/_chat_store.py:_CHATS", _make_record
)


def record_for(service: str, database: Any) -> type[Document]:
    """One document class for each service collection and database."""
    return _CHATS.record_for(service, database)


class MongoChatStore:
    """The chats of the shared runs: rows of `<service>_chats`."""

    def __init__(
        self,
        record: Any,
        ttl: dt.timedelta,
        clock: Callable[[], dt.datetime] = utcnow,
    ) -> None:
        self._record = record
        self.kept = "in the database"
        self.ttl = ttl
        self._clock = clock

    @classmethod
    async def open(
        cls,
        database: AsyncDatabase[Any],
        service: str,
        ttl: dt.timedelta,
        *,
        clock: Callable[[], dt.datetime] = utcnow,
    ) -> MongoChatStore:
        """Bind the document to the database and make its collection and
        indexes. The code that owns the store calls it once, at its start."""
        record = await _CHATS.bound(service, database)
        try:
            await record.get_pymongo_collection(database).create_indexes(
                [i.index for i in record.beanie_model.settings.indexes]
            )
        except PyMongoError as error:
            raise AccessError(
                f"the chats of the assistant could not make their indexes: "
                f"{error}",
                hint="The database user must be allowed to create indexes "
                "(the createIndex privilege on the service collection), or "
                "somebody with that right starts the panel once.",
            ) from error
        return cls(record, ttl, clock)

    def now(self) -> dt.datetime:
        return self._clock()

    def _mine(self, owner: Owner) -> dict[str, Any]:
        return {"owner": owner, "expires": {"$gt": self._clock()}}

    async def sessions(self, owner: Owner) -> list[ChatSummary]:
        rows = (
            await self._record.find(self._mine(owner))
            .sort("-touched")
            .to_list()
        )
        return [
            ChatSummary(
                str(row.id),
                row.title,
                as_utc(row.touched),
                bool(row.approvals),
            )
            for row in rows
        ]

    async def get(self, owner: Owner, chat_id: str | None) -> Chat | None:
        if chat_id is None:
            rows = (
                await self._record.find(self._mine(owner))
                .sort("-touched")
                .limit(1)
                .to_list()
            )
            row = rows[0] if rows else None
        elif ObjectId.is_valid(chat_id):
            row = await self._record.find_one(
                {**self._mine(owner), "_id": ObjectId(chat_id)}
            )
        else:
            return None
        return None if row is None else _chat_of(row)

    async def save(self, owner: Owner, chat: Chat) -> None:
        chat.touched = self._clock()
        row = self._record(
            id=ObjectId(chat.id),
            beanie_revision_id=chat.revision,
            owner=owner,
            title=chat.title,
            provider=chat.provider,
            model=chat.model,
            mode=chat.mode,
            turns=chat.turns,
            history=history_to_json(chat.history),
            approvals=chat.approvals,
            verdicts=chat.verdicts,
            running=chat.running,
            created=chat.created,
            touched=chat.touched,
            expires=chat.touched + self.ttl,
        )
        if chat.revision is None:
            await row.insert()
            await self._trim(owner, chat.id)
        else:
            try:
                await row.replace()
            except DocumentNotFoundError:
                # the row ran out while the request worked: keep the chat
                await row.insert()
        chat.revision = row.beanie_revision_id

    async def _trim(self, owner: Owner, keep: str) -> None:
        """The person has more chats than they may: the oldest idle ones go."""
        rows = (
            await self._record.find(self._mine(owner))
            .sort("-touched")
            .to_list()
        )
        now = self._clock()
        for row in rows[MAX_CHATS:]:
            if str(row.id) != keep and not _row_busy(row, now):
                await row.delete()

    async def drop(self, owner: Owner, chat_id: str) -> bool:
        if not ObjectId.is_valid(chat_id):
            return False
        row = await self._record.find_one(
            {**self._mine(owner), "_id": ObjectId(chat_id)}
        )
        if row is None or _row_busy(row, self._clock()):
            return False
        await row.delete()
        return True

    async def clear(self, owner: Owner) -> int:
        now = self._clock()
        rows = await self._record.find({"owner": owner}).to_list()
        gone = [row for row in rows if not _row_busy(row, now)]
        for row in gone:
            await row.delete()
        return len(gone)


def _row_busy(row: Any, now: dt.datetime) -> bool:
    return row.running is not None and as_utc(row.running) > now


def _chat_of(row: Any) -> Chat:
    return Chat(
        id=str(row.id),
        title=row.title,
        provider=row.provider,
        model=row.model,
        turns=list(row.turns),
        history=history_from_json(row.history),
        approvals=list(row.approvals),
        verdicts=dict(row.verdicts),
        mode=row.mode,
        created=as_utc(row.created),
        touched=as_utc(row.touched),
        running=None if row.running is None else as_utc(row.running),
        revision=row.beanie_revision_id,
    )
