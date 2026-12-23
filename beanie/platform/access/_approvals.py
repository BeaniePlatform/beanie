"""
The waiting list of new accounts.

A person who signed in through a provider and is not let in yet waits here,
with no rights, until a person who holds the right `$admin:approve` decides.
The states are `waiting`, `active` (approved) and `rejected`. A waiting person
has no user, no session and no token: nothing exists to log in with.

The rules, all here so that no page can forget one:

- nobody decides their own request (by account id or by the e-mail the
  provider asserts);
- the list can have a size limit per provider (`max_waiting`, none unless
  set): when it is full a new request is refused and nobody waiting is
  displaced;
- a waiting request can expire (`approval_days`, none unless set), checked
  when the list is read, with no background job;
- a rejected request is kept for `rejected_days` (30 unless set) and blocks a
  new request from the same provider identity meanwhile, then is removed; a
  person who may decide can bring it back to waiting;
- no secret is kept: the e-mail is data of the person, the provider token is
  never stored;
- the list is a Beanie Document in `<service_collection>_approvals`, one row
  for each person; a row that cannot be read is skipped in the lists and
  named in the log, so one bad row never hides the others.

Time is a parameter of every call (`now`), so that nothing depends on the
clock of the machine and a test can say what time it is.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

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
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie._odm.queries.update import UpdateResponse
from beanie._odm.service_records import ServiceRecords, make_index
from beanie._time import as_utc
from beanie.exceptions import AccessError, JournalError
from beanie.fields import PydanticObjectId
from beanie.platform.access._accounts import SERVICE_COLLECTION

_log = logging.getLogger("beanie.platform.access")

# the words of the states (one place: the panel and the sign-in read them)
Status = Literal["waiting", "active", "rejected"]
WAITING: Final = "waiting"
ACTIVE: Final = "active"
REJECTED: Final = "rejected"

REJECTED_DAYS = 30
NOT_WAITING = "no one is waiting under that id"
# the longest text of a provider, a subject (OIDC: 255), a name and an e-mail
NAME_CHARS = 256
EMAIL_CHARS = 320
PERSON_INDEX = "request_per_person"


@dataclass(frozen=True, slots=True)
class Approver:
    """Who decides: the id of their account and the e-mail they are known
    by, to refuse a decision about themselves."""

    uid: str | None
    email: str | None = None


class RequestFields(BaseModel):
    """What the list keeps of one request. The times are read as UTC."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(min_length=1, max_length=NAME_CHARS)
    subject: str = Field(min_length=1, max_length=NAME_CHARS)
    email: str = Field(max_length=EMAIL_CHARS)
    status: Status
    requested_at: dt.datetime
    expires_at: dt.datetime | None = None
    user_id: str | None = Field(default=None, max_length=NAME_CHARS)
    decided_at: dt.datetime | None = None
    decided_by: str | None = Field(default=None, max_length=NAME_CHARS)
    role: str | None = Field(default=None, max_length=NAME_CHARS)
    blocked_until: dt.datetime | None = None

    @field_validator(
        "requested_at",
        "expires_at",
        "decided_at",
        "blocked_until",
        mode="after",
    )
    @classmethod
    def _utc(cls, moment: dt.datetime | None) -> dt.datetime | None:
        return as_utc(moment)


class Request(RequestFields):
    """A request as the callers see it: its fields and its id."""

    id: str


class ApprovalRow(RequestFields, Document):
    """The stored request; the class of a service collection adds its
    collection name. It is not frozen: the insert sets its id."""

    model_config = ConfigDict(frozen=False)


def approvals_collection(service: str) -> str:
    """The collection of the waiting list of a service collection name."""
    return f"{service}_approvals"


def _person_index() -> IndexModel:
    return IndexModel(
        [("provider", 1), ("subject", 1)], unique=True, name=PERSON_INDEX
    )


def _make_record(service: str) -> type[ApprovalRow]:
    class ApprovalRecord(ApprovalRow):
        class Settings:
            name = approvals_collection(service)
            # binding runs with skip_indexes: the first request makes it
            indexes = [_person_index()]

    return ApprovalRecord


_APPROVALS = ServiceRecords(
    "beanie/platform/access/_approvals.py:_APPROVALS", _make_record
)


def _request(doc: Mapping[str, Any]) -> Request:
    """The request a stored row holds. A row that is not one is damaged."""
    try:
        return Request.model_validate(
            {
                **{key: value for key, value in doc.items() if key != "_id"},
                "id": str(doc.get("_id")),
            }
        )
    except ValidationError as error:
        raise AccessError(
            f"the approval request {doc.get('_id')} is damaged",
            hint="The stored request cannot be read: delete it and ask again.",
        ) from error


def _of_row(row: ApprovalRow) -> Request:
    """The request of a row that was just written or read back."""
    fields = row.model_dump(include=set(RequestFields.model_fields))
    return Request(id=str(row.id), **fields)


def _requests(docs: list[dict[str, Any]], collection: str) -> list[Request]:
    """The requests of the rows that can be read; the others are named in the
    log (only the ids: the rows hold e-mail addresses)."""
    found: list[Request] = []
    damaged: list[str] = []
    for doc in docs:
        try:
            found.append(_request(doc))
        except AccessError:
            damaged.append(str(doc.get("_id")))
    if damaged:
        _log.warning(
            "the waiting list %s holds %d damaged rows, skipped: %s",
            collection,
            len(damaged),
            ", ".join(damaged),
        )
    return found


# what the panel gives to `Approvals(around=...)`: it is asked with the request
# that ran out and the function that removes it, and returns whether it was
Around = Callable[["Request", Callable[[], Awaitable[bool]]], Awaitable[bool]]


def _ran_out(item: Request, now: dt.datetime) -> bool:
    """A request that is past its day (waiting) or past its block (rejected).
    expire() removes it; when the removal had to wait (the log could not be
    written), it must still count as gone."""
    limit = item.expires_at if item.status == WAITING else item.blocked_until
    return item.status in (WAITING, REJECTED) and (
        limit is not None and limit <= now
    )


class Approvals:
    """The waiting list kept in `<service_collection>_approvals`."""

    def __init__(
        self,
        database: AsyncDatabase[Any],
        service: str = SERVICE_COLLECTION,
        *,
        max_waiting: int | None = None,
        approval_days: int | None = None,
        rejected_days: int = REJECTED_DAYS,
        around: Around | None = None,
    ) -> None:
        self._around = around
        self._database = database
        self._service = service
        self._room = asyncio.Lock()
        self.max_waiting = max_waiting
        self.approval_days = approval_days
        self.rejected_days = rejected_days

    @property
    def collection_name(self) -> str:
        return approvals_collection(self._service)

    async def _record(self) -> type[ApprovalRow]:
        """The Document of the list, bound to its database (no collection
        and no index is made by it)."""
        return await _APPROVALS.bound(self._service, self._database)

    async def _rows(self, wanted: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The stored rows that match, as they are (a damaged one too)."""
        record = await self._record()
        return await (
            record.get_pymongo_collection(self._database)
            .find(wanted)
            .to_list()
        )

    # --------------------------------------------------------- the sign-in

    async def request(
        self,
        provider: str,
        subject: str,
        email: str,
        *,
        now: dt.datetime,
        user_id: str | None = None,
    ) -> Request:
        """
        A person who signed in and is not let in yet. The same person again
        is the same request. Refused while a rejection holds, and when the
        list of that provider is full.
        """
        if not (
            isinstance(provider, str)
            and provider
            and isinstance(subject, str)
            and subject
        ):
            raise AccessError(
                "an approval request needs a provider and a subject",
                hint="Pass the name of the provider and the id it gave the "
                "person.",
            )
        if not isinstance(email, str):
            raise AccessError(
                "an approval request needs an e-mail as text, or an empty "
                "text",
                hint="Pass an empty text when the provider gave no e-mail.",
            )
        try:
            return await self._ask(provider, subject, email, now, user_id)
        except DuplicateKeyError:
            pass  # the same person asked at the same moment: theirs is it
        try:
            return await self._ask(provider, subject, email, now, user_id)
        except DuplicateKeyError as error:
            raise AccessError(
                "the request could not be saved: the list holds another one "
                "with the same unique value",
                hint="Look at the unique indexes of the collection "
                f"{self.collection_name}: only (provider, subject) may be "
                "unique.",
            ) from error

    async def _ask(
        self,
        provider: str,
        subject: str,
        email: str,
        now: dt.datetime,
        user_id: str | None,
    ) -> Request:
        await self.expire(now=now)
        found = await self._person(provider, subject)
        if found is not None:
            if _ran_out(found, now):
                raise AccessError(
                    "the earlier request of this person ran out and could "
                    "not be removed yet",
                    hint="Try again in a moment.",
                )
            if found.status == REJECTED:
                raise AccessError(
                    "this request was rejected",
                    hint="Ask a person who approves accounts to bring it "
                    "back, or try again after "
                    f"{(found.blocked_until or now).date().isoformat()}.",
                )
            return found
        record = await self._record()
        row = record(
            provider=provider,
            subject=subject,
            email=email,
            status=WAITING,
            requested_at=now,
            expires_at=self._expiry(now),
            user_id=user_id,
        )
        await self._need_unique_person()
        # the count and the insert are one step for the requests of this
        # process; another process is caught by the count after the insert
        async with self._room:
            await self._check_room(provider, now)
            await row.insert()
        await self._keep_to_the_cap(row, provider)
        return _of_row(row)

    async def _keep_to_the_cap(self, row: Any, provider: str) -> None:
        """After the insert: when requests of other processes came in
        between the count and the insert, a row that finds the list over the
        cap takes itself back and is refused. A row stays only when the list
        was within the cap at its own count, so the cap is never passed
        (requests that arrive at the very same time may all be refused)."""
        if self.max_waiting is None:
            return
        record = await self._record()
        waiting = await record.find(
            {"provider": provider, "status": WAITING}
        ).count()
        if waiting > self.max_waiting:
            await row.delete()
            raise self._full()

    async def _person(self, provider: str, subject: str) -> Request | None:
        """The request of one person; a damaged one is an error."""
        [*rows] = await self._rows({"provider": provider, "subject": subject})
        return _request(rows[0]) if rows else None

    async def _need_unique_person(self) -> None:
        """One request for one person is a rule of the database, so two asks
        at the same moment (even from two processes) cannot make two."""
        record = await self._record()
        await make_index(
            record.get_pymongo_collection(self._database),
            _person_index(),
            what="the approval list",
            hint=f"Look at the collection {self.collection_name}: the "
            "database user needs the createIndex privilege on it, and "
            "it must hold no two requests of the same provider and "
            "subject.",
        )

    async def state(
        self, provider: str, subject: str, *, now: dt.datetime
    ) -> str | None:
        """Where a person stands, for the sign-in: waiting, active,
        rejected, or None when nobody asked."""
        await self.expire(now=now)
        found = await self._person(provider, subject)
        if found is None or _ran_out(found, now):
            return None
        return found.status

    # ------------------------------------------------------------- the list

    async def waiting(self, *, now: dt.datetime) -> list[Request]:
        """Those who wait, newest first. What has expired is gone."""
        await self.expire(now=now)
        found = _requests(
            await self._rows({"status": WAITING}), self.collection_name
        )
        return sorted(
            (item for item in found if not _ran_out(item, now)),
            key=lambda item: item.requested_at,
            reverse=True,
        )

    async def count_waiting(self, *, now: dt.datetime) -> int:
        """How many wait now, without removing anything (for a menu)."""
        record = await self._record()
        return await record.find(
            {
                "status": WAITING,
                "$or": [
                    {"expires_at": {"$exists": False}},
                    {"expires_at": None},
                    {"expires_at": {"$gt": now}},
                ],
            }
        ).count()

    async def rejected(self, *, now: dt.datetime) -> list[Request]:
        """The rejections that still hold, newest first."""
        await self.expire(now=now)
        found = _requests(
            await self._rows({"status": REJECTED}), self.collection_name
        )
        return sorted(
            (item for item in found if not _ran_out(item, now)),
            key=lambda item: item.decided_at or item.requested_at,
            reverse=True,
        )

    async def expire(self, *, now: dt.datetime) -> list[Request]:
        """Remove what has run out (a waiting request past its day, a
        rejection past its days) and say what was removed. With `around`,
        each removal is given to it first, so the caller can write it down
        before it happens; a `JournalError` from it leaves that request in
        place (it is not listed, and nothing is lost)."""
        record = await self._record()
        gone: list[Request] = []
        for query in (
            {"status": WAITING, "expires_at": {"$lte": now}},
            {"status": REJECTED, "blocked_until": {"$lte": now}},
        ):
            for found in _requests(
                await self._rows(query), self.collection_name
            ):

                async def delete(found: Request = found) -> bool:
                    removed = await record.find_one(
                        {
                            "_id": PydanticObjectId(found.id),
                            "status": found.status,
                        }
                    ).delete()
                    return bool(removed and removed.deleted_count)

                try:
                    done = (
                        await self._around(found, delete)
                        if self._around is not None
                        else await delete()
                    )
                except JournalError:
                    continue
                if done:
                    gone.append(found)
        return gone

    # --------------------------------------------------------- the decision

    async def check(
        self,
        request_id: str,
        by: Approver,
        *,
        now: dt.datetime,
        status: str = WAITING,
    ) -> Request:
        """The request an id names, if `by` may decide it now: it must be
        in the state `status` and not their own. The decisions check the same
        again when they write; this lets a caller refuse BEFORE it logs."""
        await self.expire(now=now)
        found = await self._find(request_id, now)
        if found is None or found.status != status:
            if status == REJECTED:
                raise AccessError(
                    "that request is not rejected",
                    hint="Only a rejected request can be brought back.",
                )
            raise AccessError(
                NOT_WAITING, hint="The list may have changed; reload it."
            )
        self._not_mine(found, by)
        return found

    async def approve(
        self, request_id: str, role: str, by: Approver, *, now: dt.datetime
    ) -> Request:
        """Let the person in with this role. The role is checked by the
        caller against what the approver may give."""
        found = await self._waiting(request_id, by, now)
        return await self._decide(
            found, {"status": ACTIVE, "role": role}, by, now
        )

    async def reject(
        self, request_id: str, by: Approver, *, now: dt.datetime
    ) -> Request:
        found = await self._waiting(request_id, by, now)
        return await self._decide(
            found,
            {
                "status": REJECTED,
                "blocked_until": now + dt.timedelta(days=self.rejected_days),
            },
            by,
            now,
        )

    async def restore(
        self, request_id: str, by: Approver, *, now: dt.datetime
    ) -> Request:
        """Bring a rejection back to waiting, as a new request."""
        await self.expire(now=now)
        found = await self._find(request_id, now)
        if found is None or found.status != REJECTED:
            raise AccessError(
                "that request is not rejected",
                hint="Only a rejected request can be brought back.",
            )
        self._not_mine(found, by)
        await self._check_room(found.provider, now, ignore=found.id)
        record = await self._record()
        changed = await record.find_one(
            {"_id": PydanticObjectId(found.id), "status": REJECTED}
        ).update(
            {
                "$set": {
                    "status": WAITING,
                    "requested_at": now,
                    "expires_at": self._expiry(now),
                },
                "$unset": {
                    "decided_by": "",
                    "decided_at": "",
                    "blocked_until": "",
                },
            },
            response_type=UpdateResponse.NEW_DOCUMENT,
        )
        if not isinstance(changed, ApprovalRow):
            raise AccessError(
                "that request is not rejected",
                hint="Only a rejected request can be restored.",
            )
        return _of_row(changed)

    # -------------------------------------------------------------- helpers

    def _expiry(self, now: dt.datetime) -> dt.datetime | None:
        if self.approval_days is None:
            return None
        return now + dt.timedelta(days=self.approval_days)

    async def _find(self, request_id: str, now: dt.datetime) -> Request | None:
        """The request an id names and that still counts: one that ran out
        and waits to be removed is not found."""
        try:
            key = PydanticObjectId(request_id)
        except (InvalidId, TypeError):
            return None
        [*rows] = await self._rows({"_id": key})
        found = _request(rows[0]) if rows else None
        if found is not None and _ran_out(found, now):
            return None
        return found

    async def _waiting(
        self, request_id: str, by: Approver, now: dt.datetime
    ) -> Request:
        await self.expire(now=now)
        found = await self._find(request_id, now)
        if found is None or found.status != WAITING:
            raise AccessError(
                NOT_WAITING, hint="The list may have changed; reload it."
            )
        self._not_mine(found, by)
        return found

    def _not_mine(self, found: Request, by: Approver) -> None:
        # an empty e-mail names nobody: two empty ones are not the same person
        theirs = found.email.strip().lower()
        mine = (by.uid is not None and found.user_id == by.uid) or (
            by.email is not None
            and theirs != ""
            and theirs == by.email.strip().lower()
        )
        if mine:
            raise AccessError(
                "you cannot decide your own request",
                hint="Another person who approves accounts must do it.",
            )

    @staticmethod
    def _full() -> AccessError:
        return AccessError(
            "too many people wait for approval, try later",
            hint="A person who approves accounts has to decide first.",
        )

    async def _check_room(
        self, provider: str, now: dt.datetime, *, ignore: str | None = None
    ) -> None:
        if self.max_waiting is None:
            return
        query: dict[str, Any] = {"provider": provider, "status": WAITING}
        if ignore is not None:
            query["_id"] = {"$ne": PydanticObjectId(ignore)}
        record = await self._record()
        if await record.find(query).count() >= self.max_waiting:
            raise self._full()

    async def _decide(
        self,
        found: Request,
        change: dict[str, Any],
        by: Approver,
        now: dt.datetime,
    ) -> Request:
        record = await self._record()
        changed = await record.find_one(
            {"_id": PydanticObjectId(found.id), "status": WAITING}
        ).update(
            {
                "$set": {
                    **change,
                    "decided_at": now,
                    "decided_by": by.uid or by.email or "",
                },
                "$unset": {"expires_at": ""},
            },
            response_type=UpdateResponse.NEW_DOCUMENT,
        )
        if not isinstance(changed, ApprovalRow):
            raise AccessError(
                NOT_WAITING, hint="The list may have changed; reload it."
            )
        return _of_row(changed)
