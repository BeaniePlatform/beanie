"""
The session of the embedded panel.

The site says who a person is; the panel keeps its own session, for the state
that belongs to one browser and for the CSRF token. The id is random and
means nothing (no name, no data in it). The state is a Beanie Document in
`<service_collection>_panel_sessions` with a TTL index, so every process of
the panel sees it; what the site last said about the notebook right of a
person is one in `<service_collection>_panel_notebook_rights`. The cookie
holds the id; the row holds only a hash of it. A row that is not of the
format is no session and its id is logged.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pymongo import IndexModel
from pymongo.errors import PyMongoError

from beanie import Document
from beanie._odm.service_records import (
    ServiceRecords,
    stored_row,
    ttl_index,
    unique_index,
)
from beanie._rights import Right
from beanie._session_defaults import DEFAULT_ABSOLUTE, DEFAULT_IDLE
from beanie._time import as_utc, utcnow
from beanie.auth import Role, TokenLimit
from beanie.exceptions import AdminSettingsError, AuthUnavailableError
from beanie.platform.access._role import role_from_wire, role_to_wire
from beanie.platform.admin._security import cookie_in, cookie_name
from beanie.platform.admin._store_indexes import make_store_indexes

log = logging.getLogger("beanie.platform.admin")

PANEL_COOKIE = "beanie_panel_sid"
EXPIRY_INDEX = "panel_session_expiry"
NOTEBOOK_INDEX = "panel_notebook_expiry"
TOUCH_EVERY = dt.timedelta(seconds=60)
HASH_CHARS = 64  # a SHA-256 in hex: the rights of a session


def _check_session_bounds(idle: dt.timedelta, absolute: dt.timedelta) -> None:
    if idle > absolute:
        raise AdminSettingsError(
            "session idle timeout cannot exceed absolute timeout",
            hint="Set idle to a duration at most as long as absolute.",
        )


class SessionSettings(BaseModel):
    """How long a session of the embedded panel lasts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    idle: dt.timedelta = Field(default=DEFAULT_IDLE, gt=dt.timedelta(0))
    absolute: dt.timedelta = Field(
        default=DEFAULT_ABSOLUTE, gt=dt.timedelta(0)
    )
    same_site: Literal["lax", "strict"] = "lax"

    def __init__(self, **data: Any) -> None:
        if set(data) <= {"idle", "absolute", "same_site"}:
            idle = data.get("idle", DEFAULT_IDLE)
            absolute = data.get("absolute", DEFAULT_ABSOLUTE)
            if (
                isinstance(idle, dt.timedelta)
                and isinstance(absolute, dt.timedelta)
                and idle > dt.timedelta(0)
                and absolute > dt.timedelta(0)
            ):
                _check_session_bounds(idle, absolute)
        super().__init__(**data)

    @model_validator(mode="after")
    def _check_policy(self) -> Self:
        _check_session_bounds(self.idle, self.absolute)
        return self


def _hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


def _part(text: str) -> bytes:
    """A text with its length in front, so two parts cannot run together."""
    raw = text.encode()
    return len(raw).to_bytes(4, "big") + raw


def csrf_token(key: bytes, sid: str, nonce: str) -> str:
    """The token of one session: the random value of the session and a MAC of
    it with the id (signed double submit). The person is not an input."""
    mac = hmac.new(key, _part(sid) + _part(nonce), hashlib.sha256).hexdigest()
    return f"{nonce}.{mac}"


def sid_in(headers: dict[str, str], tag: str) -> str | None:
    """The id of the session in the cookie of a request, if there is one."""
    return cookie_in(headers, cookie_name(PANEL_COOKIE, tag)) or None


def cookie_header(
    sid: str,
    *,
    path: str,
    secure: bool,
    same_site: str,
    tag: str,
    end: bool = False,
) -> str:
    parts = [
        f"{cookie_name(PANEL_COOKIE, tag)}={sid}",
        f"Path={path}",
        "HttpOnly",
        f"SameSite={same_site.capitalize()}",
    ]
    if secure:
        parts.append("Secure")
    if end:
        parts.append("Max-Age=0")
    return "; ".join(parts)


class PanelSessionData(BaseModel):
    """What a stored session holds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sid_hash: str = Field(max_length=HASH_CHARS)
    person: str
    rights: str = Field(max_length=HASH_CHARS)
    csrf: str = Field(max_length=HASH_CHARS)
    created: dt.datetime
    last_seen: dt.datetime
    expires: dt.datetime


class PanelNotebookData(BaseModel):
    """What the site last said about the notebook right of a person."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    person: str
    notebook: bool
    roles: list[dict[str, Any]]
    limit: dict[str, Any] | None
    seen: dt.datetime
    expires: dt.datetime


class PanelSessionRow(PanelSessionData, Document):
    """The stored session; the class of a service collection adds its
    collection name. A session has one row (a unique index on `sid_hash`)."""

    model_config = ConfigDict(frozen=False)


class PanelNotebookRow(PanelNotebookData, Document):
    """The stored note; a person has one (a unique index on `person`)."""


def _session_indexes() -> list[IndexModel]:
    return [ttl_index(EXPIRY_INDEX), unique_index("sid_hash")]


def _notebook_indexes() -> list[IndexModel]:
    return [ttl_index(NOTEBOOK_INDEX), unique_index("person")]


def _make_session_record(service: str) -> type[PanelSessionRow]:
    class SessionRecord(PanelSessionRow):
        class Settings:
            name = f"{service}_panel_sessions"
            indexes = _session_indexes()

    return SessionRecord


def _make_notebook_record(service: str) -> type[PanelNotebookRow]:
    class NotebookRecord(PanelNotebookRow):
        class Settings:
            name = f"{service}_panel_notebook_rights"
            indexes = _notebook_indexes()

    return NotebookRecord


_SESSIONS = ServiceRecords(
    "beanie/platform/admin/_panel_sessions.py:_SESSIONS", _make_session_record
)
_NOTEBOOKS = ServiceRecords(
    "beanie/platform/admin/_panel_sessions.py:_NOTEBOOKS",
    _make_notebook_record,
)


@dataclass(frozen=True, slots=True)
class PanelSession:
    sid: str
    person: str
    rights: str
    nonce: str
    created: dt.datetime
    last_seen: dt.datetime


class PanelSessions:
    """The rows of the sessions of the panel."""

    def __init__(
        self,
        database: Any,
        service: str,
        settings: SessionSettings,
        *,
        clock: Callable[[], dt.datetime] = utcnow,
    ) -> None:
        self._database = database
        self._service = service
        self._settings = settings
        self._clock = clock
        self._rows: Any = None
        self._notes: Any = None

    async def _sessions(self) -> Any:
        """The collection of the sessions, with its index made once for this
        object."""
        if self._rows is None:
            record = await _SESSIONS.bound(self._service, self._database)
            rows = record.get_pymongo_collection(self._database)
            await make_store_indexes(
                rows,
                _session_indexes(),
                what="the sessions of the panel",
                name=f"{self._service}_panel_sessions",
            )
            self._rows = rows
        return self._rows

    async def _notebooks(self) -> Any:
        """The collection of the notebook notes, as `_sessions`."""
        if self._notes is None:
            record = await _NOTEBOOKS.bound(self._service, self._database)
            notes = record.get_pymongo_collection(self._database)
            await make_store_indexes(
                notes,
                _notebook_indexes(),
                what="the notebook rights of the panel",
                name=f"{self._service}_panel_notebook_rights",
            )
            self._notes = notes
        return self._notes

    def _expires(
        self, created: dt.datetime, last_seen: dt.datetime
    ) -> dt.datetime:
        return min(
            last_seen + self._settings.idle,
            created + self._settings.absolute,
        )

    async def start(self, person: str, rights: str) -> PanelSession:
        """A new session with a new random id."""
        try:
            await self._sessions()
            record = _SESSIONS.record_for(self._service, self._database)
            now = self._clock()
            sid = secrets.token_urlsafe(32)
            nonce = secrets.token_urlsafe(16)
            await record(
                sid_hash=_hash(sid),
                person=person,
                rights=rights,
                csrf=nonce,
                created=now,
                last_seen=now,
                expires=self._expires(now, now),
            ).insert()
        except PyMongoError as error:
            raise _unavailable() from error
        return PanelSession(sid, person, rights, nonce, now, now)

    async def note_notebook(
        self,
        person: str,
        held: bool,
        *,
        roles: tuple[Role, ...] = (),
        limit: TokenLimit | None = None,
    ) -> None:
        """Write down what the site said now about the right of the person to
        the notebook, together with their host roles and token limit, whatever
        way the request came (a session of ours, a session of the site, a
        bearer token). Written when it changes, and renewed once a minute
        while it is used."""
        wire_roles = [role_to_wire(role) for role in roles]
        wire_limit = None if limit is None else limit.wire()
        try:
            notes = await self._notebooks()
            now = self._clock()
            row = stored_row(
                PanelNotebookData,
                await notes.find_one({"person": person}),
                log,
            )
            if (
                row is not None
                and row.notebook is held
                and row.roles == wire_roles
                and row.limit == wire_limit
                and now - as_utc(row.seen) < TOUCH_EVERY
                and as_utc(row.expires) > now
            ):
                return
            await notes.update_one(
                {"person": person},
                {
                    "$set": PanelNotebookData(
                        person=person,
                        notebook=held,
                        roles=wire_roles,
                        limit=wire_limit,
                        seen=now,
                        expires=now + self._settings.idle,
                    ).model_dump()
                },
                upsert=True,
            )
        except PyMongoError as error:
            raise _unavailable() from error

    async def _note(
        self, person: str, **more: Any
    ) -> PanelNotebookData | None:
        """The note of a person that has not run out, with what else `more`
        asks of the stored row."""
        try:
            notes = await self._notebooks()
            return stored_row(
                PanelNotebookData,
                await notes.find_one(
                    {
                        "person": person,
                        "expires": {"$gt": self._clock()},
                        **more,
                    }
                ),
                log,
            )
        except PyMongoError as error:
            raise _unavailable() from error

    async def notebook_principal(
        self, person: str
    ) -> tuple[tuple[Role, ...], TokenLimit | None] | None:
        """The host roles and token limit last recorded for `person` (not
        older than the idle limit), or None if unknown or expired."""
        row = await self._note(person)
        if row is None:
            return None
        roles = tuple(role_from_wire(item) for item in row.roles)
        limit = (
            None
            if row.limit is None
            else TokenLimit.from_wire(row.limit, right_types=(Right,))
        )
        return roles, limit

    async def notebook_held(self, person: str) -> bool:
        """Whether the last word of the site about the person gave them the
        right to the notebook, and is not older than the idle limit. Asked of
        the store, so every process gives one answer; unknown is no."""
        return await self._note(person, notebook=True) is not None

    async def find(
        self, sid: str, person: str, rights: str
    ) -> PanelSession | None:
        """The session of this id for this person with these rights. A session
        that ran out, or that belongs to another person or to other rights, is
        destroyed and is None."""
        try:
            rows = await self._sessions()
            key = _hash(sid)
            row = stored_row(
                PanelSessionData, await rows.find_one({"sid_hash": key}), log
            )
            if row is None:
                return None
            now = self._clock()
            created, seen = as_utc(row.created), as_utc(row.last_seen)
            over = (
                now - seen >= self._settings.idle
                or now - created >= self._settings.absolute
            )
            if over or row.person != person or row.rights != rights:
                await rows.delete_one({"sid_hash": key})
                return None
            if now - seen >= TOUCH_EVERY:
                await rows.update_one(
                    {"sid_hash": key},
                    {
                        "$set": {
                            "last_seen": now,
                            "expires": self._expires(created, now),
                        }
                    },
                )
                seen = now
        except PyMongoError as error:
            raise _unavailable() from error
        return PanelSession(sid, person, rights, row.csrf, created, seen)

    async def end(self, sid: str) -> bool:
        """Destroy a session (the person is gone, or the host logged out).
        Whether there was one."""
        try:
            rows = await self._sessions()
            row = await rows.find_one_and_delete({"sid_hash": _hash(sid)})
            if row is not None and "person" in row:
                # the right to the notebook goes with the session; the next
                # request of the person, if the site still allows it, writes it again
                await (await self._notebooks()).delete_one(
                    {"person": row["person"]}
                )
        except PyMongoError as error:
            raise _unavailable() from error
        return row is not None

    async def end_all(self, person: str) -> int:
        """Destroy every session and the notebook-right note of one person.
        Returns the number of session rows removed."""
        try:
            rows = await self._sessions()
            result = await rows.delete_many({"person": person})
            await (await self._notebooks()).delete_one({"person": person})
        except PyMongoError as error:
            raise _unavailable() from error
        return int(result.deleted_count)


def _unavailable() -> AuthUnavailableError:
    return AuthUnavailableError(
        "the store of the sessions of the panel did not answer, so it is not "
        "known who is asking",
        hint="Try again in a moment; nobody was logged out.",
        code="sessions_unavailable",
    )


def check_login_url(url: str) -> None:
    """Validate `login_url` for embedded mode: safe relative path or http(s) URL."""
    if (
        not url
        or url != url.strip()
        or "\\" in url
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in url)
    ):
        raise AdminSettingsError(
            f"login_url must be a safe relative path or http(s) URL, got {url!r}",
            hint='Set login_url to a path starting with "/" (for example "/login") or an https:// URL.',
            code="login_url",
        )
    if url.startswith("/"):
        if url.startswith("//"):
            raise AdminSettingsError(
                f"login_url cannot be protocol-relative, got {url!r}",
                hint='Set login_url to a path starting with a single "/" (for example "/login") or an https:// URL.',
                code="login_url",
            )
        return
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise AdminSettingsError(
            f"login_url must be a path starting with '/' or an http(s) URL, got {url!r}",
            hint='Set login_url to a path starting with "/" (for example "/login") or an https:// URL.',
            code="login_url",
        )


def require_embedded_user_id(name: str, user_id: str | None) -> None:
    """Refuse an embedded Principal that carries no stable `user_id`."""
    if not user_id:
        raise AdminSettingsError(
            f"embedded Principal {name!r} requires a non-empty user_id",
            hint='Pass a stable user_id on Principal, for example Principal(name="pat", user_id="u-123").',
        )
