"""Too many wrong passwords lock a name, or an address, for a while."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from pymongo import ASCENDING, IndexModel
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._time import as_utc, utcnow
from beanie.auth._address import limit_key, warn_address_locked
from beanie.auth._identifiers import canonical_name
from beanie.exceptions import IdentifierError, UsageError

SHARED_COLLECTION = "_beanie_login_throttle"
# a key is cut to this many characters before it is folded: the folding can
# make text longer and must not run on whatever size a client sends
MAX_KEY = 256
# between the name and the address in the key of a pair
_SEP = "\x1f"
_EMAIL_SCOPE = "email"
_ACCOUNT_SCOPE = "account"
_INTERNAL_SCOPE = "internal"


class _EmailThrottleKey(str):
    """A built-in email identity already prepared by Auth."""


class _AccountThrottleKey(str):
    """An internal per-account throttle key (exact user id, no case folding)."""


class _InternalThrottleKey(str):
    """An internal non-user throttle key (such as over-long identifiers)."""


def _check_storable(text: str, label: str) -> None:
    try:
        text.encode()
    except UnicodeEncodeError as error:
        # such text cannot be stored by a throttle, and a replacement
        # character could put it in the counter of a real name
        raise IdentifierError(
            f"the {label} is not text that can be stored",
            hint="Remove any unpaired Unicode surrogate characters.",
        ) from error


def _check_limit(limit: int) -> None:
    if limit < 1:
        raise UsageError(
            "limit must be at least 1",
            hint="Pass an integer limit of 1 or greater.",
        )


def _name(text: str) -> tuple[str, str]:
    _check_storable(text, "name of a login attempt")
    # Give internal and email keys separate scopes from legacy folded names.
    if isinstance(text, _EmailThrottleKey):
        return _EMAIL_SCOPE, str(text)
    if isinstance(text, _AccountThrottleKey):
        return _ACCOUNT_SCOPE, str(text)
    if isinstance(text, _InternalThrottleKey):
        return _INTERNAL_SCOPE, str(text)
    return "", canonical_name(text[:MAX_KEY])


@dataclass(frozen=True, slots=True)
class CounterState:
    """Live fixed-window state of one counter key."""

    count: int
    expires_at: datetime
    last: datetime


@dataclass(frozen=True, slots=True)
class AttemptAllowed:
    """The try was reserved: go on and check the password (or the code)."""


@dataclass(frozen=True, slots=True)
class AttemptDeferred:
    """The try was not reserved: ask again after `seconds`."""

    seconds: float


class Throttle(Protocol):
    """
    What `Auth` needs from a login throttle. Each method may be plain or
    `async`: when it returns an awaitable, `Auth` waits for it.

    `attempt` is the one step that checks the limit of an account and counts
    one try, so two requests at the same time cannot both take the last try:
    it answers `AttemptAllowed()` (the try is counted) or
    `AttemptDeferred(seconds)` (nothing is counted). A wrong password then
    needs no second call for the account; a right one calls `succeeded`,
    which gives the tries back. `failed_address` counts a wrong try against
    an address only. `wait` and `failed` stay for what only asks or only
    counts (a registration, say).
    """

    def attempt(
        self, user: str, address: str | None
    ) -> (
        AttemptAllowed
        | AttemptDeferred
        | Awaitable[AttemptAllowed | AttemptDeferred]
    ): ...

    def failed_address(
        self, address: str | None
    ) -> None | Awaitable[None]: ...

    def wait(
        self, user: str, address: str | None
    ) -> float | Awaitable[float]: ...

    def failed(
        self, user: str, address: str | None
    ) -> None | Awaitable[None]: ...

    def succeeded(self, user: str) -> None | Awaitable[None]: ...


class LoginThrottle:
    """
    Too many wrong passwords lock a name from one address, or an address, for
    the rest of the window. In memory: with several instances of the
    application each counts for itself.

    The lock is for the pair of a name and an address, so a stranger who
    knows the name of an administrator locks only his own address, not the
    administrator. A name tried wrong `per_user` times from anywhere is
    slowed down instead: the next try waits `slow_delay` seconds after the
    last wrong one. Without an address the name itself is the pair.
    """

    def __init__(
        self,
        *,
        per_user: int = 5,
        per_address: int = 30,
        window: float = 900.0,
        slow_delay: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limits = {"pair": per_user, "address": per_address}
        self._slow_after = per_user
        self._slow_delay = slow_delay
        self._window = window
        self._clock = clock
        self._failures: dict[tuple[str, str, str], deque[float]] = {}
        self._swept = clock()
        self._warned = False
        self._lock = threading.Lock()

    @property
    def tracked(self) -> int:
        """How many pairs, names and addresses are being counted."""
        return len(self._failures)

    @staticmethod
    def _pair(
        name: tuple[str, str], address: str | None
    ) -> tuple[str, str, str]:
        scope, value = name
        return "pair", scope, f"{value}{_SEP}{address or ''}"

    def _recent(self, key: tuple[str, str, str]) -> deque[float]:
        """The wrong tries of a key inside the window; empty keys are dropped."""
        events = self._failures.get(key)
        if events is None:
            return deque()
        horizon = self._clock() - self._window
        while events and events[0] < horizon:
            events.popleft()
        if not events:
            del self._failures[key]
        return events

    def _lock_wait(self, user: str, address: str | None) -> float:
        """Seconds to wait for a hard pair or address lock (excluding per-name
        slow-down)."""
        address = limit_key(address) if address else None
        name = _name(user)
        now = self._clock()
        longest = 0.0
        locks = [self._pair(name, address)]
        if address:
            locks.append(("address", "", address))
        for key in locks:
            events = self._recent(key)
            if len(events) >= self._limits[key[0]]:
                longest = max(longest, events[0] + self._window - now)
                if key[0] == "address" and not self._warned:
                    self._warned = True
                    warn_address_locked(key[2])
        return max(longest, 0.0)

    def wait(self, user: str, address: str | None) -> float:
        """Seconds to wait before another try, 0 when trying is allowed."""
        longest = self._lock_wait(user, address)
        name = _name(user)
        now = self._clock()
        named = self._recent(("user", *name))
        if len(named) >= self._slow_after:
            longest = max(longest, named[-1] + self._slow_delay - now)
        return max(longest, 0.0)

    def _sweep(self, now: float) -> None:
        if now - self._swept >= self._window:
            for key in list(self._failures):
                self._recent(key)
            self._swept = now

    def failed(self, user: str, address: str | None) -> None:
        address = limit_key(address) if address else None
        with self._lock:
            now = self._clock()
            self._sweep(now)
            name = _name(user)
            keys = [self._pair(name, address), ("user", *name)]
            if address:
                keys.append(("address", "", address))
            for key in keys:
                self._failures.setdefault(key, deque()).append(now)

    def failed_address(self, address: str | None) -> None:
        """Count one wrong try against an address and no name."""
        if not address:
            return
        with self._lock:
            now = self._clock()
            self._sweep(now)
            key = ("address", "", limit_key(address))
            self._failures.setdefault(key, deque()).append(now)

    def attempt(
        self, user: str, address: str | None
    ) -> AttemptAllowed | AttemptDeferred:
        """
        Check the limit and count one try of the name and address, in one
        step. A right password releases the address try via `_release_address`.
        """
        address = limit_key(address) if address else None
        with self._lock:
            delay = self.wait(user, address)
            if delay > 0:
                return AttemptDeferred(delay)
            now = self._clock()
            self._sweep(now)
            name = _name(user)
            keys = [self._pair(name, address), ("user", *name)]
            if address:
                keys.append(("address", "", address))
            for key in keys:
                self._failures.setdefault(key, deque()).append(now)
            return AttemptAllowed()

    def _release_address(self, address: str | None) -> None:
        if not address:
            return
        with self._lock:
            key = ("address", "", limit_key(address))
            entries = self._failures.get(key)
            if entries:
                entries.pop()
                if not entries:
                    del self._failures[key]

    def succeeded(self, user: str) -> None:
        with self._lock:
            self._forget(user)

    def _forget(self, user: str) -> None:
        name = _name(user)
        self._failures.pop(("user", *name), None)
        scope, value = name
        prefix = f"{value}{_SEP}"
        for key in [
            key
            for key in self._failures
            if key[:2] == ("pair", scope) and key[2].startswith(prefix)
        ]:
            del self._failures[key]


class MongoKeyedCounter:
    """
    Fixed-window counters keyed by arbitrary strings, stored in a MongoDB
    collection with a TTL index on `expires_at` so every instance on that
    database shares them and finished windows expire automatically.

    Each key gets its own `window`-second window starting at its first
    increment. The default `prefix` isolates generic counter keys from
    `MongoThrottle` login keys inside `SHARED_COLLECTION`.
    """

    def __init__(
        self,
        database: AsyncDatabase[Any],
        *,
        collection: str = SHARED_COLLECTION,
        window: float = 900.0,
        prefix: str = "counter:",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if window <= 0:
            raise UsageError(
                "window must be positive",
                hint="Pass a positive number of seconds for `window`.",
            )
        _check_storable(prefix, "prefix of a counter")
        self._collection = database[collection]
        self._window = window
        self._prefix = prefix
        self._clock = clock or utcnow
        self._ready = False

    def _storage_key(self, key: str) -> str:
        if not key:
            raise UsageError(
                "counter key must not be empty",
                hint="Pass a non-empty string key.",
            )
        _check_storable(key, "key of a counter")
        return f"{self._prefix}{key}"

    @wrap_driver_errors
    async def prepare(self) -> None:
        if not self._ready:
            await self._collection.create_indexes(
                [IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=0)]
            )
            self._ready = True

    def _count_stage(
        self, now: datetime, extra: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """The update that adds one try to a key, in a window that starts
        with the first try."""
        ends = now + timedelta(seconds=self._window)
        live = {"$gt": ["$expires_at", now]}
        fields: dict[str, Any] = {
            "failures": {"$cond": [live, {"$add": ["$failures", 1]}, 1]},
            "expires_at": {"$cond": [live, "$expires_at", ends]},
            "last": now,
        }
        if extra:
            for name, value in extra.items():
                fields[name] = (
                    {"$literal": value} if isinstance(value, dict) else value
                )
        return {"$set": fields}

    async def _live(
        self, keys: Sequence[str], now: datetime
    ) -> dict[str, CounterState]:
        storage_to_key = {self._storage_key(key): key for key in keys}
        if not storage_to_key:
            return {}
        live: dict[str, CounterState] = {}
        async for found in self._collection.find(
            {"_id": {"$in": list(storage_to_key)}}
        ):
            ends = as_utc(found["expires_at"])
            if ends <= now:
                continue
            live[storage_to_key[found["_id"]]] = CounterState(
                count=found["failures"],
                expires_at=ends,
                last=as_utc(found["last"]),
            )
        return live

    @wrap_driver_errors
    async def get_many(self, keys: Sequence[str]) -> dict[str, CounterState]:
        """Return live (non-expired) counter states for the requested keys."""
        return await self._live(keys, as_utc(self._clock()))

    @wrap_driver_errors
    async def wait(self, limits: Mapping[str, int]) -> float:
        """Seconds until the slowest over-limit key resets, or 0.0."""
        for key, limit in limits.items():
            self._storage_key(key)
            _check_limit(limit)
        if not limits:
            return 0.0
        now = as_utc(self._clock())
        live = await self._live(list(limits), now)
        longest = 0.0
        for key, state in live.items():
            if state.count >= limits[key]:
                longest = max(
                    longest, (state.expires_at - now).total_seconds()
                )
        return longest

    @wrap_driver_errors
    async def increment(
        self, key: str, *, extra: Mapping[str, Any] | None = None
    ) -> None:
        """Increment one key in its current fixed window."""
        storage_key = self._storage_key(key)
        await self.prepare()
        now = as_utc(self._clock())
        await self._collection.update_one(
            {"_id": storage_key}, [self._count_stage(now, extra)], upsert=True
        )

    @wrap_driver_errors
    async def increment_many(self, keys: Sequence[str]) -> None:
        """Increment every key in `keys` at the same timestamp."""
        storage_keys = [self._storage_key(key) for key in keys]
        if not storage_keys:
            return
        await self.prepare()
        now = as_utc(self._clock())
        stage = [self._count_stage(now)]
        for storage_key in storage_keys:
            await self._collection.update_one(
                {"_id": storage_key}, stage, upsert=True
            )

    async def _reserve_where(
        self,
        key: str,
        now: datetime,
        free: Sequence[dict[str, Any]],
        *,
        extra: Mapping[str, Any] | None = None,
    ) -> bool:
        """Count one try of a key when `free` says it may be counted, in one
        write: a key that is full makes the upsert meet its own document
        (a duplicate key), which is the refusal."""
        # Callers that make the counter of a new key at the same moment all
        # miss it, and all but one meet the new document as a duplicate key
        # although the counter is not full. Once the document exists the
        # second write is decided by `free` alone, so one more write is
        # enough: a duplicate key the second time is the refusal.
        storage_key = self._storage_key(key)
        for _ in range(2):
            try:
                await self._collection.update_one(
                    {"_id": storage_key, "$or": list(free)},
                    [self._count_stage(now, extra)],
                    upsert=True,
                )
            except DuplicateKeyError:
                continue
            return True
        return False

    @wrap_driver_errors
    async def reserve(
        self, key: str, limit: int
    ) -> AttemptAllowed | AttemptDeferred:
        """Atomically check `count < limit` and increment in one write."""
        storage_key = self._storage_key(key)
        _check_limit(limit)
        await self.prepare()
        now = as_utc(self._clock())
        taken = await self._reserve_where(
            key,
            now,
            [{"expires_at": {"$lte": now}}, {"failures": {"$lt": limit}}],
        )
        if taken:
            return AttemptAllowed()
        found = await self._collection.find_one({"_id": storage_key})
        ends = as_utc(found["expires_at"]) if found else now
        return AttemptDeferred(max((ends - now).total_seconds(), 0.0))

    @wrap_driver_errors
    async def decrement(self, key: str) -> None:
        """Decrement one key's count by 1, floored at 0."""
        storage_key = self._storage_key(key)
        await self._collection.update_one(
            {"_id": storage_key},
            [
                {
                    "$set": {
                        "failures": {
                            "$max": [0, {"$subtract": ["$failures", 1]}]
                        }
                    }
                }
            ],
        )

    @wrap_driver_errors
    async def reset(self, *keys: str) -> None:
        """Delete the specified keys from the counter collection."""
        storage_keys = [self._storage_key(key) for key in keys]
        if not storage_keys:
            return
        await self._collection.delete_many({"_id": {"$in": storage_keys}})

    @wrap_driver_errors
    async def _delete_where(self, filter_doc: Mapping[str, Any]) -> None:
        await self._collection.delete_many(filter_doc)


class MongoThrottle:
    """
    The same limits as `LoginThrottle` (a lock for a name from one address
    and for an address, a slow down for a name), counted in a MongoDB
    collection, so every instance of the application on that database
    shares them.

    The window is fixed: it starts with the first wrong password of a name or
    an address and ends `window` seconds later, then the count starts over.
    A time-to-live index removes finished windows.
    """

    def __init__(
        self,
        database: AsyncDatabase[Any],
        *,
        collection: str = SHARED_COLLECTION,
        per_user: int = 5,
        per_address: int = 30,
        window: float = 900.0,
        slow_delay: float = 2.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._counter = MongoKeyedCounter(
            database,
            collection=collection,
            window=window,
            prefix="",
            clock=clock,
        )
        self._limits = {"pair": per_user, "address": per_address}
        self._slow_after = per_user
        self._slow_delay = slow_delay
        self._clock = clock or utcnow
        self._warned = False

    @staticmethod
    def _keys(name: tuple[str, str], address: str | None) -> list[str]:
        scope, value = name
        prefix = f"{scope}:" if scope else ""
        keys = [
            f"{prefix}pair:{value}{_SEP}{address or ''}",
            f"{prefix}user:{value}",
        ]
        if address:
            keys.append(f"address:{address}")
        return keys

    @staticmethod
    def _user_value(name: tuple[str, str]) -> str | dict[str, str]:
        scope, value = name
        return {scope: value} if scope else value

    async def _wait(
        self, user: str, address: str | None, *, include_slowdown: bool
    ) -> float:
        address = limit_key(address) if address else None
        now = as_utc(self._clock())
        longest = 0.0
        pair, named, *rest = self._keys(_name(user), address)
        keys = [pair, *rest]
        if include_slowdown:
            keys.append(named)
        live = await self._counter._live(keys, now)
        pair_state = live.get(pair)
        if pair_state is not None and pair_state.count >= self._limits["pair"]:
            longest = max(
                longest, (pair_state.expires_at - now).total_seconds()
            )
        if address is not None:
            addr_state = live.get(rest[0])
            if (
                addr_state is not None
                and addr_state.count >= self._limits["address"]
            ):
                longest = max(
                    longest, (addr_state.expires_at - now).total_seconds()
                )
                if not self._warned:
                    self._warned = True
                    warn_address_locked(address)
        if include_slowdown:
            named_state = live.get(named)
            if (
                named_state is not None
                and named_state.count >= self._slow_after
            ):
                pause = (
                    self._slow_delay - (now - named_state.last).total_seconds()
                )
                longest = max(longest, pause)
        return longest

    @wrap_driver_errors
    async def wait(self, user: str, address: str | None) -> float:
        """Seconds to wait before another try, 0 when trying is allowed."""
        return await self._wait(user, address, include_slowdown=True)

    @wrap_driver_errors
    async def _lock_wait(self, user: str, address: str | None) -> float:
        """Seconds to wait for a hard pair or address lock (excluding per-name
        slow-down)."""
        return await self._wait(user, address, include_slowdown=False)

    @wrap_driver_errors
    async def failed(self, user: str, address: str | None) -> None:
        address = limit_key(address) if address else None
        name = _name(user)
        owner = self._user_value(name)
        for key in self._keys(name, address):
            extra = None if key.startswith("address:") else {"user": owner}
            await self._counter.increment(key, extra=extra)

    @wrap_driver_errors
    async def failed_address(self, address: str | None) -> None:
        """Count one wrong try against an address and no name."""
        if not address:
            return
        await self._counter.increment(f"address:{limit_key(address)}")

    async def _release_address(self, address: str | None) -> None:
        if not address:
            return
        await self._counter.prepare()
        await self._counter.decrement(f"address:{limit_key(address)}")

    @wrap_driver_errors
    async def attempt(
        self, user: str, address: str | None
    ) -> AttemptAllowed | AttemptDeferred:
        """
        Check the limit and count one try of the address and the name, in
        one conditional write per counter (so parallel bursts cannot pass
        `per_address` or `per_user`). A right password releases the address
        reservation via `_release_address`.
        """
        address = limit_key(address) if address else None
        await self._counter.prepare()
        now = as_utc(self._clock())
        name = _name(user)
        owner = {"user": self._user_value(name)}
        pair, named, *_ = self._keys(name, address)
        addr_key = f"address:{address}" if address else None
        if addr_key is not None and address is not None:
            taken = await self._counter._reserve_where(
                addr_key,
                now,
                [
                    {"expires_at": {"$lte": now}},
                    {"failures": {"$lt": self._limits["address"]}},
                ],
            )
            if not taken:
                if not self._warned:
                    self._warned = True
                    warn_address_locked(address)
                found = await self._counter._collection.find_one(
                    {"_id": addr_key}
                )
                ends = as_utc(found["expires_at"]) if found else now
                return AttemptDeferred(max((ends - now).total_seconds(), 0.0))
        taken = await self._counter._reserve_where(
            pair,
            now,
            [
                {"expires_at": {"$lte": now}},
                {"failures": {"$lt": self._limits["pair"]}},
            ],
            extra=owner,
        )
        if not taken:
            if addr_key is not None:
                await self._counter.decrement(addr_key)
            found = await self._counter._collection.find_one({"_id": pair})
            ends = as_utc(found["expires_at"]) if found else now
            return AttemptDeferred(max((ends - now).total_seconds(), 0.0))
        taken = await self._counter._reserve_where(
            named,
            now,
            [
                {"expires_at": {"$lte": now}},
                {"failures": {"$lt": self._slow_after}},
                {"last": {"$lte": now - timedelta(seconds=self._slow_delay)}},
            ],
            extra=owner,
        )
        if not taken:
            # the slow down refused after the pair and address were counted:
            # give both back
            await self._counter.decrement(pair)
            if addr_key is not None:
                await self._counter.decrement(addr_key)
            found = await self._counter._collection.find_one({"_id": named})
            last = (
                as_utc(found["last"])
                if found is not None
                else now - timedelta(seconds=self._slow_delay)
            )
            pause = self._slow_delay - (now - last).total_seconds()
            return AttemptDeferred(max(pause, 0.0))
        return AttemptAllowed()

    @wrap_driver_errors
    async def succeeded(self, user: str) -> None:
        # the name and every pair of it, from any address
        await self._counter._delete_where(
            {"user": self._user_value(_name(user))}
        )
