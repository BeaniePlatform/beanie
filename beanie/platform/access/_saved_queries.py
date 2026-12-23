"""
Saved queries kept in `<service_collection>_saved_queries`, for every instance
of a server, one Beanie Document for each query and owner: the name, the query
as a JSON text (so a query with operator names never meets the rules for field
names), the description and the owner: the id of the person (`local` in the
local mode, nothing for a query that belongs to nobody), with the name the
person had when the query was saved, so that an administrator can still say
whose it was after the person was deleted. Nothing is written until a query
is saved.

Reading never writes: a row that is not a saved query of this format (no name,
no owner field, no readable query, a text over its limit) is skipped and its
id is logged, so one bad row never hides the others.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from bson.errors import InvalidId
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)
from pymongo import IndexModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._odm.queries.update import UpdateResponse
from beanie._odm.service_records import ServiceRecords, make_index
from beanie._time import utcnow
from beanie.fields import PydanticObjectId
from beanie.platform.access._accounts import SERVICE_COLLECTION
from beanie.platform.access._journal import NAME_CHARS
from beanie.platform.explore._store import (
    EVERYONE,
    MAX_DESCRIPTION,
    QueryStore,
)

log = logging.getLogger("beanie.platform.access")

# who is who: user id to user name, as the accounts know them
Directory = Callable[[], Awaitable[Mapping[str, str]]]

DIRECTORY_SECONDS = 5.0
QUERY_NAME_CHARS = 64
OWNER_NAME_INDEX = "saved_per_owner_and_name"


class SavedQuery(BaseModel):
    """What a stored saved query holds. `owner_id` has no default: a row
    without the field is not a saved query of this format."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=QUERY_NAME_CHARS)
    query_json: str
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION)
    owner_id: str | None = Field(max_length=NAME_CHARS)
    owner_name: str | None = Field(default=None, max_length=NAME_CHARS)
    created: dt.datetime | None = None
    changed: dt.datetime | None = None

    @field_validator("query_json")
    @classmethod
    def _readable(cls, text: str) -> str:
        json.loads(text)
        return text


class SavedQueryRow(SavedQuery, Document):
    """The stored row; the class of a service collection adds its collection
    name. A person has one row for each name (a unique index)."""

    model_config = ConfigDict(frozen=False)


def saved_queries_collection(service: str) -> str:
    """The collection of the saved queries of a service collection name."""
    return f"{service}_saved_queries"


def _per_owner_index() -> IndexModel:
    return IndexModel(
        [("owner_id", 1), ("name", 1)],
        unique=True,
        name=OWNER_NAME_INDEX,
    )


def _make_record(service: str) -> type[SavedQueryRow]:
    class SavedQueryRecord(SavedQueryRow):
        class Settings:
            name = saved_queries_collection(service)
            # binding runs with skip_indexes: the first save makes it by hand
            indexes = [_per_owner_index()]

    return SavedQueryRecord


_QUERIES = ServiceRecords(
    "beanie/platform/access/_saved_queries.py:_QUERIES", _make_record
)


def _stored(doc: Mapping[str, Any]) -> dict[str, Any] | None:
    """The query a row holds, or None when it is not a saved query of this
    format. Only the id is logged: the content may be private."""
    ref = doc.get("_id")
    try:
        row = SavedQuery.model_validate(
            {key: value for key, value in doc.items() if key != "_id"}
        )
    except (TypeError, ValueError, ValidationError):
        log.warning(
            "a saved query is skipped, it is not a query of this format: %s",
            ref,
        )
        return None
    return {
        "name": row.name,
        "query": json.loads(row.query_json),
        "description": row.description,
        # where the row is stored: a delete goes there, not to an address
        # rebuilt from (owner, name)
        "ref": str(ref),
    }


class ServiceBacking:
    """The backing of `QueryStore` in `<service>_saved_queries`."""

    def __init__(
        self,
        database: AsyncDatabase[Any],
        collection: str = SERVICE_COLLECTION,
        *,
        directory: Directory | None = None,
    ) -> None:
        self._database = database
        self._service = collection
        self._owner: Any = EVERYONE
        # set by whoever knows the people (the accounts); without it an owner
        # counts as live and an old owner name cannot be mapped
        self.directory = directory
        self._people: tuple[float, Mapping[str, str]] | None = None

    async def _record(self) -> type[SavedQueryRow]:
        return await _QUERIES.bound(self._service, self._database)

    async def _known(self) -> Mapping[str, str] | None:
        if self.directory is None:
            return None
        now = time.monotonic()
        if (
            self._people is not None
            and now - self._people[0] < DIRECTORY_SECONDS
        ):
            return self._people[1]
        people = await self.directory()
        self._people = (now, people)
        return people

    def only(self, owner: str | None) -> ServiceBacking:
        """A backing that loads only the queries of one person (and the
        shared ones, which have no owner): what a client that is not an
        administrator may see, so it never reads the others."""
        scoped = copy.copy(self)
        scoped._owner = owner
        return scoped

    async def load(self) -> list[dict[str, Any]]:
        """Every saved query (those of one person with `only`). It only
        reads."""
        people = await self._known()
        record = await self._record()
        found: list[dict[str, Any]] = []
        wanted: dict[str, Any] = {}
        if self._owner is not EVERYONE:
            wanted["owner_id"] = {"$in": [self._owner, None]}
        async for doc in record.get_pymongo_collection(self._database).find(
            wanted
        ):
            item = _stored(doc)
            if item is not None:
                item.update(
                    self._shown(doc["owner_id"], doc.get("owner_name"), people)
                )
                found.append(item)
        return found

    @staticmethod
    def _shown(
        owner: str | None,
        snapshot: str | None,
        people: Mapping[str, str] | None,
    ) -> dict[str, Any]:
        """The owner of a query as the reader shows it: the name now, or the
        name it had when the person is gone."""
        live = people is not None and owner in people
        orphan = people is not None and owner is not None and not live
        name = people[owner] if live and people and owner else snapshot
        return {"owner": owner, "owner_name": name, "orphan": orphan}

    async def save(self, name: str, item: Mapping[str, Any]) -> str:
        now = utcnow()
        owner = item.get("owner")
        record = await self._record()
        row = record(
            name=name,
            query_json=json.dumps(item["query"]),
            description=item.get("description"),
            owner_id=owner,
            owner_name=item.get("owner_name"),
            created=now,
            changed=now,
        )
        await make_index(
            record.get_pymongo_collection(self._database),
            _per_owner_index(),
            what="the saved queries",
            hint=f"Look at the collection {saved_queries_collection(self._service)}: "
            "the database user needs the createIndex privilege on it, and "
            "it must hold no two queries of one person with one name.",
        )
        mine: dict[str, Any] = {"owner_id": owner, "name": name}
        update = {
            "$set": {
                "name": row.name,
                "query_json": row.query_json,
                "description": row.description,
                "owner_id": row.owner_id,
                "owner_name": row.owner_name,
                "changed": now,
            }
        }
        # the upsert itself repeats its update when another save inserted
        # the row in between; the id comes from the write, so a delete at
        # the same moment cannot leave a save without one
        written = await record.find_one(mine).upsert(
            update, on_insert=row, response_type=UpdateResponse.NEW_DOCUMENT
        )
        return str(
            written.id if isinstance(written, SavedQueryRow) else row.id
        )

    async def delete(self, ref: str) -> None:
        record = await self._record()
        try:
            key = PydanticObjectId(ref)
        except (InvalidId, TypeError):
            return  # nothing is stored under an id that is none
        await record.find_one({"_id": key}).delete()


class ReaderStores:
    """The saved queries one reader works with, for the MCP server and the
    admin panel alike (one rule, one implementation): an administrator uses
    the store that loads them all, any other reader a store of their own
    that loads only their own queries and the shared ones, so it never reads
    the others. The store of a person is made once and kept, so a request
    reads the database only when its refresh time is up. A store with no
    backing (nothing is kept in the database) is the same for everyone."""

    def __init__(self, store: QueryStore) -> None:
        self.store = store
        self._scoped: dict[str | None, QueryStore] = {}

    def of(self, owner: str | None, admin: bool) -> QueryStore:
        backing = self.store.backing
        if admin or not isinstance(backing, ServiceBacking):
            return self.store
        if owner not in self._scoped:
            self._scoped[owner] = QueryStore(backing=backing.only(owner))
        return self._scoped[owner]
