"""
Named queries.

A saved query is the same plain data that runs, `{"collection": ...,
"pipeline": [...]}`, stored under a name. It is checked when it is saved and
can be written out as JSON.

The store lives in memory. With a backing (the service collection, in the
server mode) every save and delete is also written there, and `refresh`
reads what other instances wrote, so all instances share the queries. The
server itself never writes files.

Every query has an owner (the id of the person who saved it; in the local mode
the one implicit owner, `local`). The name is unique together with the owner:
two people may both keep `paid_orders`, and nothing the store says ever names
another owner. A query is visible only to its owner and to an administrator,
who sees all of them; when it runs the policy of whoever runs it applies. A
person keeps at most `MAX_SAVED_PER_OWNER` queries.
Saving a name again replaces the person's own query; the owner or an
administrator may delete it. A query saved with no owner (kept by older
versions) is open to everyone. A person who was removed leaves their queries
behind as orphans that only an administrator sees. Reading calls take `user`
(the owner id, no default) and `admin`; the whole store is read only with
the explicit `user=EVERYONE` (the store itself, a dump).

An administrator may find several queries under one name. They are addressed
as `owner/name`; a bare name that matches several answers with the addresses to
choose from. The rules of an address:

- the part before the last `/` is the owner: its id, or when no owner has that
  id, the name of its owner (the id always wins);
- a query with no owner is `-/name` (`NOBODY`), the same in the lists, in the
  hints and when it is found;
- the name after the `/` is 1 to 64 letters, digits, dots, dashes or
  underscores, and the whole address is at most `MAX_ADDRESS` characters; any
  other text is refused with a short text that does not repeat it;
- a hint lists at most `MAX_HINT_NAMES` names and counts the rest.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, Protocol

from beanie._odm.utils.driver_errors import WRAPPED_DRIVER_CLASSES
from beanie.exceptions import (
    ExternalError,
    MalformedQueryError,
    QueryStoreUnavailableError,
)
from beanie.platform.explore._errors import suggestion
from beanie.platform.explore._spec import parse_query, require_query_size

_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
MAX_DESCRIPTION = 1_000  # characters; a longer note is refused

# what stands for "no owner" in the address of a query: `-/name`. It cannot be
# the id of a person, and it is the one used in the service collection too.
NOBODY = "-"

MAX_SAVED_PER_OWNER = 100  # queries one person keeps; more are refused
MAX_ADDRESS = 300  # characters of an address from a caller
MAX_HINT_NAMES = 20  # names a hint lists before it says "... and K more"

# what a failing database raises: the driver's errors and ours. Anything else
# is a bug in the code of a backing and is not hidden.
_DOWN: tuple[type[Exception], ...] = (ExternalError, *WRAPPED_DRIVER_CLASSES)


class StoreBacking(Protocol):
    """Where saved queries are kept for all instances: a database."""

    async def load(self) -> list[dict[str, Any]]:
        """
        Every saved query, one dictionary each: name, query, description,
        owner (an id, or None), owner_name (the name to show), orphan
        (the owner is a person who was removed) and ref (where it is
        stored, text, kept for `delete`).
        """
        ...

    async def save(self, name: str, item: Mapping[str, Any]) -> str:
        """Write a query under (owner of the item, name), replacing one that
        the same owner kept under that name. Returns its `ref`: where it is
        stored, which `delete` is given."""
        ...

    async def delete(self, ref: str) -> None:
        """Remove the saved query stored at `ref` (as `load` and `save`
        gave it); one nobody has is no error."""


REFRESH_SECONDS = 2.0

# "Every person": the one explicit way to read the whole store (the store
# itself, a dump). A reading call has no default for `user`, so a call that
# forgot to name the reader fails at once instead of seeing everything.
EVERYONE: Any = object()

# "Every collection": the one explicit way to name no limit on what a reader
# may open (the store itself, a dump). A reading call has no default for
# `on`, so a call that forgot to name the collections fails at once.
ALL_COLLECTIONS: Any = object()

Key = tuple["str | None", str]


def _reads_only(item: Mapping[str, Any], on: Collection[str]) -> bool:
    """Whether every collection a query reads (joins included) or writes
    (`$out`, `$merge`) is one of `on` (`ALL_COLLECTIONS`: the caller names no
    limit)."""
    if on is ALL_COLLECTIONS:
        return True
    parsed = parse_query(item["query"])
    return all(name in on for name in (*parsed.reads, *parsed.writes))


def _visible(
    item: Mapping[str, Any],
    user: Any,
    admin: bool,
    on: Collection[str],
) -> bool:
    """Whether a reader sees a query: by its owner, and only if every
    collection it reads is one the reader may use (`on`)."""
    if not _reads_only(item, on):
        return False
    if user is EVERYONE or admin:
        return True
    owner = item.get("owner")
    return owner is None or owner == user


def _listed(names: Sequence[str]) -> str:
    """The names for a hint: a few, and how many more there are."""
    if len(names) <= MAX_HINT_NAMES:
        return ", ".join(names) or "none"
    more = len(names) - MAX_HINT_NAMES
    return ", ".join(names[:MAX_HINT_NAMES]) + f", ... and {more} more"


def _text_of(what: str, value: Any) -> str:
    """`value` when it is text, else a Beanie error that says what was given
    (its type only: a value from a caller is not repeated)."""
    if not isinstance(value, str):
        raise MalformedQueryError(
            f"{what} must be text, got {type(value).__name__}",
            hint="Pass the name of a saved query as a string, for example "
            "'paid_orders'.",
        )
    return value


def _require_json(value: Any, path: str = "") -> None:
    """Refuse a value `json.dumps` cannot write (a datetime, an ObjectId, a
    set, a key that is not text), naming where it is."""
    if isinstance(value, Mapping):
        for key, inner in value.items():
            if not isinstance(key, str):
                raise MalformedQueryError(
                    f"a key of a saved query must be text, got "
                    f"{type(key).__name__}",
                    hint="Write the key as a string.",
                    path=path or None,
                )
            _require_json(inner, f"{path}.{key}" if path else key)
    elif isinstance(value, list | tuple):
        for index, inner in enumerate(value):
            _require_json(inner, f"{path}[{index}]")
    elif value is not None and not isinstance(value, str | int | float):
        raise MalformedQueryError(
            f"a saved query can hold only JSON values, got "
            f"{type(value).__name__}",
            hint="Write a date or an id as text, for example "
            '"2026-01-01"; the query runs from JSON.',
            path=path or None,
        )


def label_of(item: Mapping[str, Any]) -> str:
    """How an owner is shown to an administrator."""
    name = item.get("owner_name") or item.get("owner") or "nobody"
    return f"(deleted user {name})" if item.get("orphan") else str(name)


class QueryStore:
    def __init__(
        self,
        *,
        backing: StoreBacking | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._items: dict[Key, dict[str, Any]] = {}
        self.backing = backing
        self._clock = clock
        self._loaded: float | None = None
        # one read or write of the backing at a time: a read that started
        # before a write cannot end after it and put the old state back
        self._lock = asyncio.Lock()
        self.skipped: list[str] = []
        # the kind of the last failed refresh, None when the last one worked
        self.last_error: str | None = None

    # -------------------------------------------------------------- reading

    def _seen(
        self, user: Any, admin: bool, on: Collection[str]
    ) -> list[tuple[Key, dict[str, Any]]]:
        return sorted(
            (
                (key, item)
                for key, item in self._items.items()
                if _visible(item, user, admin, on)
            ),
            key=lambda pair: (pair[0][1], str(pair[0][0])),
        )

    @staticmethod
    def _address(key: Key, taken: Mapping[str, int]) -> str:
        owner, name = key
        if taken[name] < 2:
            return name
        return f"{NOBODY if owner is None else owner}/{name}"

    @staticmethod
    def _counted(seen: list[tuple[Key, dict[str, Any]]]) -> dict[str, int]:
        taken: dict[str, int] = {}
        for key, _ in seen:
            taken[key[1]] = taken.get(key[1], 0) + 1
        return taken

    def names(
        self,
        *,
        user: Any,
        admin: bool = False,
        on: Collection[str],
    ) -> list[str]:
        """
        What a reader may call a query. A person sees their own and the
        shared ones; a name that several owners hold (an administrator sees
        them all) is listed once for each, as `owner/name`.
        """
        seen = self._seen(user, admin, on)
        if not admin and user is not EVERYONE:
            # a person's own query goes before a shared one of that name
            return sorted({key[1] for key, _ in seen})
        taken = self._counted(seen)
        return [self._address(key, taken) for key, _ in seen]

    def entries(
        self,
        *,
        user: Any,
        admin: bool = False,
        on: Collection[str],
    ) -> list[dict[str, Any]]:
        """The queries a reader may see, each with its address, its owner,
        its collection and its description, for a list that shows the
        owner. A person who is not an administrator sees a name once: the
        own query before a shared one, as `get` reads it."""
        seen = self._seen(user, admin, on)
        everyone = admin or user is EVERYONE
        if not everyone:
            own = {key[1] for key, _ in seen if key[0] == user}
            seen = [
                (key, item)
                for key, item in seen
                if key[0] == user or key[1] not in own
            ]
        taken = self._counted(seen)
        return [
            {
                "name": key[1],
                "address": self._address(key, taken) if everyone else key[1],
                "owner": item.get("owner"),
                "owner_label": label_of(item),
                "collection": item["query"]["collection"],
                "orphan": bool(item.get("orphan")),
                "description": item["description"],
            }
            for key, item in seen
        ]

    def get(
        self,
        name: str,
        *,
        user: Any,
        admin: bool = False,
        on: Collection[str],
    ) -> dict[str, Any]:
        return copy.deepcopy(self._item(name, user, admin, on)[1]["query"])

    def describe(
        self,
        name: str,
        *,
        user: Any,
        admin: bool = False,
        on: Collection[str],
    ) -> dict[str, Any]:
        key, item = self._item(name, user, admin, on)
        return {
            "name": key[1],
            "description": item["description"],
            "owner": item.get("owner"),
            "owner_label": label_of(item),
            "query": copy.deepcopy(item["query"]),
        }

    def _item(
        self,
        address: str,
        user: Any,
        admin: bool,
        on: Collection[str],
    ) -> tuple[Key, dict[str, Any]]:
        key = self._find(address, user, admin, on)
        if key is None:
            # a query of someone else, or on a collection the reader may not
            # use, looks the same as no query
            seen = self.names(user=user, admin=admin, on=on)
            raise MalformedQueryError(
                f"no saved query '{address}'" + suggestion(address, seen),
                hint="Saved queries: " + _listed(seen) + ".",
            )
        return key, self._items[key]

    def _find(
        self,
        address: str,
        user: Any,
        admin: bool,
        on: Collection[str],
    ) -> Key | None:
        """
        The key of the one query an address names, None when there is none;
        an error that lists the owners when a bare name matches several for
        a reader who sees them all.
        """
        _text_of("the address of a saved query", address)
        owner_ref, _, name = address.rpartition("/")
        if len(address) > MAX_ADDRESS or not _NAME.fullmatch(name):
            raise MalformedQueryError(
                "that is not the address of a saved query",
                hint="An address is a name of 1 to 64 letters, digits, dots, "
                "dashes or underscores, with an owner and a / in front when "
                "several owners keep it.",
            )
        found = [
            (key, item)
            for key, item in self._items.items()
            if key[1] == name and _visible(item, user, admin, on)
        ]
        if owner_ref == NOBODY:
            found = [pair for pair in found if pair[0][0] is None]
        elif owner_ref:
            by_id = [pair for pair in found if pair[0][0] == owner_ref]
            found = by_id or [
                (key, item)
                for key, item in found
                if not item.get("orphan")
                and item.get("owner_name") == owner_ref
            ]
        elif len(found) > 1 and user is not EVERYONE and not admin:
            # a person's own query goes before a shared one of that name
            own = [pair for pair in found if pair[0][0] == user]
            found = own or found[:1]
        if not found:
            return None
        if len(found) > 1:
            owners = _listed(
                [
                    f"{label_of(item)} "
                    f"({NOBODY if key[0] is None else key[0]}/{name})"
                    for key, item in found
                ]
            )
            raise MalformedQueryError(
                f"several saved queries are named '{name}'",
                hint=f"Say which one: {owners}.",
            )
        return found[0][0]

    # -------------------------------------------------------------- writing

    def _refuse_with_backing(self, what: str) -> None:
        """The sync methods change only the memory; with a backing the next
        refresh would drop the change, so they refuse."""
        if self.backing is not None:
            raise MalformedQueryError(
                f"{what} cannot be used when the queries are kept in a "
                "database",
                hint=f"Use a{what} instead: it also writes to the database "
                "and checks the owner.",
            )

    def save(
        self,
        name: str,
        query: Mapping[str, Any],
        description: str | None = None,
    ) -> None:
        self._refuse_with_backing("save")
        item = self._prepare(name, query, description, saving=True)
        item.update(owner=None, owner_name=None, orphan=False)
        self._items[None, name] = item

    async def refresh(self, max_age: float = REFRESH_SECONDS) -> None:
        """
        Read the queries other instances saved, if the last read is older
        than `max_age` seconds. A database that cannot be read leaves what
        is known (and `last_error` says so). Without a backing there is
        nothing to do.
        """
        try:
            await self._read(max_age)
        except QueryStoreUnavailableError as error:
            self.last_error = type(error.__cause__).__name__
            logging.getLogger("beanie.platform.explore").warning(
                "saved queries could not be read, keeping the known ones: %s",
                error.__cause__,
            )

    def _fresh(self, max_age: float) -> bool:
        return (
            self._loaded is not None
            and max_age > 0
            and self._clock() - self._loaded < max_age
        )

    async def _read(self, max_age: float) -> None:
        """`refresh` that raises `QueryStoreUnavailableError` when the
        database cannot be read."""
        if self.backing is None or self._fresh(max_age):
            return
        async with self._lock:
            await self._load(max_age)

    async def _load(self, max_age: float) -> None:
        """The read itself, under the lock. A caller that waited for the lock
        finds the state fresh when another one read meanwhile."""
        if self.backing is None or self._fresh(max_age):
            return
        now = self._clock()
        try:
            stored = await self.backing.load()
        except _DOWN as error:
            raise QueryStoreUnavailableError(
                f"the saved queries could not be read ({type(error).__name__})",
                hint="The database may be unreachable, or the database user "
                "may not read the service collection.",
            ) from error
        self.last_error = None
        self._loaded = now
        fresh = QueryStore()
        fresh.skipped = fresh._fill(stored, skip_bad=True)
        self._items = fresh._items
        self.skipped = fresh.skipped

    async def asave(
        self,
        name: str,
        query: Mapping[str, Any],
        description: str | None = None,
        *,
        user: str | None = None,
        owner_name: str | None = None,
        on: Collection[str],
    ) -> None:
        """
        Save a query for the person `user` (their id), in memory and in the
        backing. A name the person already has is replaced (the last write
        wins: nothing checks that someone else saved it meanwhile), unless
        that query reads a collection that is not one of `on`: the person
        cannot see it, so the name cannot be used and the query stays. A
        query that another person keeps under that name is not touched, and
        an administrator who saves it gets a query of their own.
        """
        async with self._lock:
            await self._save_locked(
                name, query, description, user, owner_name, on
            )

    async def _save_locked(
        self,
        name: str,
        query: Mapping[str, Any],
        description: str | None,
        user: str | None,
        owner_name: str | None,
        on: Collection[str],
    ) -> None:
        await self._read_before(f"'{name}' could not be saved")
        held = self._items.get((user, name))
        if held is not None and not _reads_only(held, on):
            raise MalformedQueryError(
                f"the name '{name}' cannot be used",
                hint="Choose another name for the saved query.",
            )
        own = sum(1 for owner, _ in self._items if owner == user)
        if held is None and own >= MAX_SAVED_PER_OWNER:
            raise MalformedQueryError(
                f"you keep {own} saved queries, the most there can be is "
                f"{MAX_SAVED_PER_OWNER}",
                hint="Delete a saved query you no longer need, or save under "
                "a name you already have.",
            )
        item = self._prepare(name, query, description, saving=True)
        item.update(owner=user, owner_name=owner_name, orphan=False)
        if self.backing is not None:
            try:
                item["ref"] = await self.backing.save(name, item)
            except _DOWN as error:
                raise QueryStoreUnavailableError(
                    f"'{name}' could not be saved ({type(error).__name__})",
                    hint="The database may be unreachable, or the database "
                    "user may not write the service collection.",
                ) from error
        self._items[user, name] = item

    async def _read_before(self, what: str) -> None:
        """The read a write starts with, under the lock the write holds. A
        database that fails here is raised, not logged: a write over a state
        nobody could read is not made."""
        try:
            await self._load(0)
        except QueryStoreUnavailableError as error:
            raise QueryStoreUnavailableError(
                f"{what} ({type(error.__cause__).__name__})",
                hint=error.beanie_hint,
            ) from error.__cause__

    async def adelete(
        self,
        name: str,
        *,
        user: str | None = None,
        admin: bool = False,
        on: Collection[str],
    ) -> None:
        """Delete a query, in memory and in the backing. Only its owner or
        an administrator can see it, and so delete it; `on` narrows what
        can be seen to the queries on those collections."""
        async with self._lock:
            await self._delete_locked(name, user, admin, on)

    async def _delete_locked(
        self,
        name: str,
        user: str | None,
        admin: bool,
        on: Collection[str],
    ) -> None:
        await self._read_before(f"'{name}' could not be removed")
        key, found = self._item(name, user, admin, on)
        if self.backing is not None:
            if "ref" not in found:
                raise MalformedQueryError(
                    f"'{name}' has no stored id, so it cannot be removed "
                    "from the database",
                    hint="A backing must give a text `ref` for every query "
                    "in `load` and from `save`.",
                )
            try:
                await self.backing.delete(found["ref"])
            except _DOWN as error:
                raise QueryStoreUnavailableError(
                    f"'{name}' could not be removed ({type(error).__name__})",
                    hint="The database may be unreachable.",
                ) from error
        del self._items[key]

    def _prepare(
        self,
        name: str,
        query: Mapping[str, Any],
        description: str | None,
        *,
        saving: bool = False,
    ) -> dict[str, Any]:
        """Check a query and return the item to keep; change nothing. A query
        that is saved (`saving`) does not write; one that is loaded is kept
        as it is, and the readers who may not open what it writes do not see
        it."""
        _text_of("the name of a saved query", name)
        if not _NAME.fullmatch(name):
            raise MalformedQueryError(
                f"{name[:70]!r} is not a usable name",
                hint="Use 1 to 64 letters, digits, dots, dashes or "
                "underscores.",
            )
        if description is not None and (
            not isinstance(description, str)
            or len(description) > MAX_DESCRIPTION
        ):
            raise MalformedQueryError(
                "the description of a saved query must be text of at most "
                f"{MAX_DESCRIPTION} characters",
                hint="Write a short note, or leave the description out.",
            )
        require_query_size(query)
        parsed = parse_query(query)
        if saving:
            parsed.require_read_only()
        stored = parsed.stored()
        _require_json(stored)
        return {"query": stored, "description": description}

    def delete(self, name: str) -> None:
        self._refuse_with_backing("delete")
        key, _ = self._item(name, EVERYONE, False, ALL_COLLECTIONS)
        del self._items[key]

    def dumps(self) -> str:
        """The queries with their owners. The order of the keys inside a
        query stays as saved; only the names are sorted."""
        rows = [
            {
                "name": key[1],
                **{k: v for k, v in self._items[key].items() if k != "ref"},
            }
            for key in sorted(self._items, key=lambda k: (k[1], str(k[0])))
        ]
        return json.dumps({"queries": rows}, indent=2)

    @classmethod
    def loads(cls, text: str, *, keep_owner: bool = True) -> QueryStore:
        """Read what `dumps` wrote (older versions wrote a dictionary by
        name). The owners are kept, so a round trip does not open a private
        query to everyone. With `keep_owner=False` no query has an
        owner; two queries that share a name are then a Beanie error, not a
        silent loss."""
        store = cls()
        try:
            document = json.loads(text)
        except ValueError as error:
            raise MalformedQueryError(
                "the saved queries are not valid JSON",
                hint="Load the text that `dumps` wrote.",
            ) from error
        if not isinstance(document, Mapping):
            raise MalformedQueryError(
                "the saved queries must be a JSON object with a "
                '"queries" list',
                hint='Load the text that `dumps` wrote: {"queries": [...]}.',
            )
        queries = document.get("queries", [])
        if isinstance(queries, Mapping):
            queries = [
                {"name": n, **item} if isinstance(item, Mapping) else item
                for n, item in queries.items()
            ]
        if not isinstance(queries, list):
            raise MalformedQueryError(
                '"queries" must be a list of queries',
                hint='Write {"queries": [{"name": "...", "query": {...}}]}.',
                path="queries",
            )
        store._fill(queries, keep_owner=keep_owner)
        return store

    def _row(
        self, row: Any, position: int
    ) -> tuple[str, str | None, str | None, dict[str, Any]]:
        """
        One row of a file or of the database: its name, owner, owner name
        and the item to keep. Anything else than an object with a text name,
        a query, and an owner and owner name that are text or None is a
        Beanie error that names the row.
        """
        path = f"queries[{position}]"
        if not isinstance(row, Mapping):
            raise MalformedQueryError(
                "a saved query must be an object",
                hint='Write {"name": "...", "query": {...}}.',
                path=path,
            )
        name = row.get("name")
        if not isinstance(name, str):
            raise MalformedQueryError(
                "a saved query needs a name that is text",
                hint='Write "name": "paid_orders".',
                path=path,
            )
        if "query" not in row:
            raise MalformedQueryError(
                "a saved query needs a query",
                hint='Write "query": {"collection": "...", "pipeline": []}.',
                path=path,
            )
        owner, owner_name = row.get("owner"), row.get("owner_name")
        for what, value in (("owner", owner), ("owner_name", owner_name)):
            if value is not None and not isinstance(value, str):
                raise MalformedQueryError(
                    f"{what} must be text or empty, got "
                    f"{type(value).__name__}",
                    hint=f'Write "{what}": "anna", or leave it out.',
                    path=path,
                )
        try:
            item = self._prepare(name, row["query"], row.get("description"))
        except MalformedQueryError as error:
            raise MalformedQueryError(
                error.message, hint=error.beanie_hint, path=path
            ) from error
        if isinstance(row.get("ref"), str):
            item["ref"] = row["ref"]
        return name, owner, owner_name, item

    def _fill(
        self,
        rows: Sequence[Mapping[str, Any]],
        *,
        keep_owner: bool = True,
        skip_bad: bool = False,
    ) -> list[str]:
        """Load queries. Returns the names skipped when `skip_bad` is set."""
        skipped: list[str] = []
        clashes: set[str] = set()
        for position, row in enumerate(rows):
            try:
                name, owner, owner_name, item = self._row(row, position)
            except MalformedQueryError:
                if not skip_bad:
                    raise
                skipped.append(
                    str(row.get("name", ""))
                    if isinstance(row, Mapping)
                    else ""
                )
                continue
            if not keep_owner:
                owner = owner_name = None
            if (owner, name) in self._items and not keep_owner:
                clashes.add(name)
            item.update(
                owner=owner,
                owner_name=owner_name,
                orphan=bool(row.get("orphan")) and keep_owner,
            )
            self._items[owner, name] = item
        if clashes:
            called = ", ".join(f'"{name}"' for name in sorted(clashes))
            raise MalformedQueryError(
                f"two queries are called {called}",
                hint="Load with keep_owner=True, or rename one of the "
                "queries that share a name.",
            )
        return sorted(skipped)
