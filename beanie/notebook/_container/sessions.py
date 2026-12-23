"""
The session table of the notebook runner (design note, section 5).

One session is one container of one person; each notebook of the person is a
kernel inside it. The table starts and stops them through an
`Executor`, keeps the limits (notebooks per person, people in total, idle, age,
one cell) and cleans up containers that no session owns. It holds
no engine code and does no I/O of its own, so the fake executor tests all of
it. The clock is a parameter so tests do not sleep.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import posixpath
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from beanie.exceptions import ContainerError
from beanie.notebook._container.executor import Executor
from beanie.notebook._container.limits import (
    Limits,
    ResolvedLimits,
    capped,
)
from beanie.notebook._container.login import Login
from beanie.notebook._container.profile import (
    build_spec,
    check_spec,
)

NOTEBOOK_LABEL = ("beanie.notebook", "1")
log = logging.getLogger("beanie.notebook.runner")
KEEP_STOPPED = 1000


@dataclass(frozen=True)
class RunnerConfig:
    """What the runner decides; the panel can only ask for less."""

    runner_id: str
    images: Mapping[str, str]  # image key to image reference
    defaults: Limits = field(default_factory=Limits)
    caps: Limits = field(default_factory=Limits)
    require_digest: bool = True  # a tag can be replaced; pin by digest
    runtime: str | None = None
    # keys the hash of the person in the labels: a secret, not in any repr
    label_key: str = field(default="", repr=False)
    relay_directory: str | None = None  # where the relay sockets are made
    # the login of the operator (direct notebook): the password is not in
    # any printed form of it
    login: Login | None = None
    # A session lives only as long as the panel keeps saying its person still
    # holds the right (it renews every few seconds). When the panel stops
    # saying so, for any reason, the session ends. None: no lease.
    lease_seconds: float | None = None
    # no call to the engine may take longer: a hung engine must not hold
    # up the closing of the database socket of any session
    engine_seconds: float = 30.0


@dataclass
class Session:
    id: str
    person: str
    notebook: str
    handle: str
    image: str
    limits: ResolvedLimits
    started: float
    last_used: float
    state: str = (
        "running"  # running, stopping (the engine would not) or stopped
    )
    cell_since: float | None = None
    stop_reason: str = ""
    # the panel must renew before this; None while the session is starting
    # (the panel has no session id to vouch for until it is ready)
    lease_until: float | None = None
    # the name of the login this session uses (None: the default login)
    login: str | None = None
    # the kernel of each notebook of the person in this container
    kernels: dict[str, str] = field(default_factory=dict)
    # when the cell of each kernel began (cell_since is the oldest)
    cells: dict[str, float] = field(default_factory=dict)


MAIN_KERNEL = "main"


class PersonLocks:
    """One lock for each person, kept only while somebody holds it or waits
    for it (a lock dropped while a task waits would let a later task run at
    the same time as the waiter)."""

    def __init__(self) -> None:
        self._entries: dict[str, list[Any]] = {}  # lock and number of users

    def __len__(self) -> int:
        return len(self._entries)

    @contextlib.asynccontextmanager
    async def of(self, person: str) -> AsyncIterator[None]:
        entry = self._entries.setdefault(person, [asyncio.Lock(), 0])
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if entry[1] == 0:
                del self._entries[person]


def kernel_name(notebook: str, taken: Mapping[str, str]) -> str:
    """The kernel of a notebook: the first one of a container is the main
    kernel of the supervisor, the others get a fixed name made of the notebook
    (a notebook id may hold any character, a kernel name may not)."""
    if MAIN_KERNEL not in taken.values():
        return MAIN_KERNEL
    return "k-" + hashlib.sha256(notebook.encode()).hexdigest()[:20]


class RelayLike(Protocol):
    """What the table needs of the relay (`relay.Relay` is one)."""

    async def open(self, session_id: str, person: str) -> Path: ...

    async def close(self, session_id: str) -> Any: ...


class SessionTable:
    def __init__(
        self,
        executor: Executor,
        config: RunnerConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_stopped: Callable[[Session, str], Awaitable[None]] | None = None,
        relay: RelayLike | None = None,
        relays: Mapping[str, RelayLike] | None = None,
        cell_grace: float = 0.0,
    ) -> None:
        # the runner stops a container for a cell only this long after the
        # limit of the cell: the bridge ends the kernel of the cell first
        self._cell_grace = cell_grace
        self._on_stopped = on_stopped
        # the relay of each login: the default one (no name) and the named
        self._relays: dict[str | None, RelayLike] = {}
        for name, held in (relays or {}).items():
            self._relays[name] = held
        if relay is not None:
            self._relays[None] = relay
        self._executor = executor
        self._config = config
        self._clock = clock
        self._by_id: dict[str, Session] = {}
        self._starting: set[tuple[str, str]] = set()
        self._stopping: dict[str, asyncio.Task[None]] = {}
        # one start at a time for each person: two notebooks that start
        # together must find the same container
        self._locks = PersonLocks()
        # the limits of the runner itself, never lowered by a request
        self._own = capped(None, config.defaults, config.caps)
        self.stopped: list[tuple[str, str]] = []

    # -- reading ----------------------------------------------------------

    def sessions(self) -> list[Session]:
        return list(self._by_id.values())

    def find(self, session_id: str, person: str) -> Session | None:
        """The session (running or stopping), only for the person it belongs to."""
        session = self._by_id.get(session_id)
        if session is not None and session.person == person:
            return session
        return None

    def get(self, session_id: str, person: str) -> Session | None:
        """The running session, only for the person it belongs to."""
        session = self.find(session_id, person)
        if session is not None and session.state == "running":
            return session
        return None

    def any_of_person(self, person: str) -> Session | None:
        """The container of the person (running or stopping), if there is one."""
        for session in self._by_id.values():
            if session.person == person:
                return session
        return None

    def of_person(self, person: str) -> Session | None:
        """The running container of the person, if there is one."""
        session = self.any_of_person(person)
        if session is not None and session.state == "running":
            return session
        return None

    def status(self, session_id: str, person: str) -> dict[str, Any] | None:
        session = self.find(session_id, person)
        if session is None:
            return None
        now = self._clock()
        return {
            "state": session.state,
            "notebook": session.notebook,
            "running_cell": session.cell_since is not None,
            "idle_left": session.limits.idle_seconds
            - (now - session.last_used),
            "age_left": session.limits.age_seconds - (now - session.started),
        }

    # -- start and stop ---------------------------------------------------

    async def start(
        self,
        person: str,
        notebook: str,
        *,
        image: str = "default",
        limits: Limits | None = None,
        login: str | None = None,
    ) -> Session:
        """The container of the person, with a kernel for this notebook: a
        running container of the person takes the notebook as one more
        kernel, otherwise one is made."""
        reference = self._config.images.get(image)
        if reference is None:
            raise ContainerError(
                f"the image {image!r} is not one of the runner's images",
                "image",
                hint="Images of this runner: "
                + ", ".join(sorted(self._config.images))
                + ".",
            )
        async with self._locks.of(person):
            return await self._start_locked(
                person, notebook, image, reference, limits, login
            )

    async def _start_locked(
        self,
        person: str,
        notebook: str,
        image: str,
        reference: str,
        limits: Limits | None,
        login: str | None,
    ) -> Session:
        key = (person, notebook)
        existing = self.any_of_person(person)
        if existing is not None and existing.state == "stopping":
            raise ContainerError(
                "this person's container is still stopping",
                "stopping",
                hint="Wait for the runner to finish stopping the container, "
                "then try again.",
            )
        have = existing
        if have is not None and image != have.image:
            raise ContainerError(
                f"this person's container runs the image {have.image!r}, "
                f"not {image!r}",
                "image",
                hint="Stop the other notebooks of the person first.",
            )
        if have is not None and notebook in have.kernels:
            raise ContainerError(
                "this notebook has a running container already",
                "exists",
                hint="Stop or restart it.",
            )
        self._check_room(person)
        if have is not None:
            have.kernels[notebook] = kernel_name(notebook, have.kernels)
            return have
        got = capped(limits, self._config.defaults, self._config.caps)
        session_id = secrets.token_hex(8)
        spec = build_spec(
            session=session_id,
            person=person,
            runner_id=self._config.runner_id,
            image=reference,
            limits=got,
            runtime=self._config.runtime,
            label_key=self._config.label_key,
            relay_socket=self.relay_socket(session_id),
        )
        check_spec(
            spec,
            require_digest=self._config.require_digest,
            relay_directory=self._config.relay_directory,
        )
        self._starting.add(key)
        try:
            try:
                relay = self._relays.get(login)
                if relay is not None:
                    # the socket must exist before the container is made
                    await relay.open(session_id, person)
                handle = await self._executor.start(spec)
            except ContainerError:
                await self._close_relay(session_id, login)
                raise
            except Exception as error:
                await self._close_relay(session_id, login)
                log.warning(
                    "the engine refused to start a container: %s", error
                )
                raise ContainerError(
                    "the engine refused to start the container",
                    "engine",
                    hint="The administrator checks the log of the runner.",
                ) from error
            now = self._clock()
            session = Session(
                session_id, person, notebook, handle, image, got, now, now
            )
            session.login = login
            session.kernels[notebook] = kernel_name(notebook, {})
            self._by_id[session_id] = session
            return session
        finally:
            self._starting.discard(key)

    def _lease_end(self, now: float) -> float | None:
        seconds = self._config.lease_seconds
        return None if seconds is None else now + seconds

    def renew(self, session_id: str, person: str) -> bool:
        """The panel says the person still holds the right: the lease runs
        on. False when there is no such running session of this person."""
        session = self.get(session_id, person)
        if session is None:
            return False
        session.lease_until = self._lease_end(self._clock())
        return True

    async def _close_relay(
        self, session_id: str, login: str | None = None
    ) -> None:
        relay = self._relays.get(login)
        if relay is not None:
            try:
                await relay.close(session_id)
            except Exception as error:
                log.warning(
                    "the relay of session %s did not close: %s",
                    session_id,
                    error,
                )

    def relay_socket(self, session_id: str) -> str | None:
        """The socket file the relay makes for this session, if there is a
        relay (the direct notebook)."""
        folder = self._config.relay_directory
        if folder is None:
            return None
        return posixpath.join(folder, f"{session_id}.sock")

    def _check_room(self, person: str) -> None:
        people = {s.person for s in self._by_id.values()}
        people |= {p for p, _ in self._starting}
        mine = sum(
            len(s.kernels) for s in self._by_id.values() if s.person == person
        )
        mine += sum(1 for p, _ in self._starting if p == person)
        if mine >= self._own.per_person:
            raise ContainerError(
                f"you have {mine} running notebooks, the most allowed",
                "limit",
                hint="Stop another notebook first.",
            )
        if person not in people and len(people) >= self._own.total:
            raise ContainerError(
                "the runner has all its containers in use",
                "limit",
                hint="Try again later, or ask the administrator to raise "
                "the total.",
            )

    async def stop(self, session_id: str, reason: str) -> None:
        """
        Stop and remove the container, then forget the session. Concurrent
        calls for the same session await the in-flight stop instead of
        running `executor.stop` or emitting journal events twice. When the
        engine will not, the session stays as `stopping` and `reap` (or a
        later `stop`) tries again.
        """
        inflight = self._stopping.get(session_id)
        if inflight is not None:
            await asyncio.shield(inflight)
            return
        session = self._by_id.get(session_id)
        if session is None:
            return
        task = asyncio.create_task(self._stop_once(session, reason))
        self._stopping[session_id] = task
        await asyncio.shield(task)

    async def _stop_once(self, session: Session, reason: str) -> None:
        session_id = session.id
        try:
            # the connection to the database ends FIRST: a query of a cell that
            # is being stopped cannot go on while the container is slow to die
            await self._close_relay(session_id, session.login)
            try:
                await asyncio.wait_for(
                    self._executor.stop(session.handle),
                    self._config.engine_seconds,
                )
            except Exception as error:
                session.state = "stopping"
                session.stop_reason = session.stop_reason or reason
                log.warning(
                    "cannot stop the container of session %s: %s",
                    session_id,
                    error,
                )
                raise ContainerError(
                    "the container could not be stopped yet",
                    "engine",
                    hint="The runner tries again.",
                ) from error
            self._by_id.pop(session_id, None)
            session.state = "stopped"
            self.stopped.append((session_id, reason))
            del self.stopped[:-KEEP_STOPPED]
            if self._on_stopped is not None:
                await self._on_stopped(session, reason)
        finally:
            self._stopping.pop(session_id, None)

    async def stop_each(
        self, sessions: list[Session], reason: str
    ) -> list[str]:
        """Stop each one on its own; the ones that would not are returned."""
        failed: list[str] = []
        for session in sessions:
            try:
                await self.stop(session.id, reason)
            except Exception:
                log.exception("the session %s would not stop", session.id)
                failed.append(session.id)
        return failed

    async def stop_person(self, person: str, reason: str) -> list[str]:
        return await self.stop_each(
            [s for s in self.sessions() if s.person == person], reason
        )

    async def stop_all(self, reason: str) -> list[str]:
        return await self.stop_each(self.sessions(), reason)

    # -- use --------------------------------------------------------------

    def touch(self, session_id: str) -> None:
        session = self._by_id.get(session_id)
        if session is not None:
            session.last_used = self._clock()

    def cell_started(self, session_id: str, kernel: str = MAIN_KERNEL) -> None:
        session = self._by_id.get(session_id)
        if session is not None:
            now = session.last_used = self._clock()
            session.cells[kernel] = now
            session.cell_since = min(session.cells.values())

    def cell_ended(self, session_id: str, kernel: str = MAIN_KERNEL) -> None:
        session = self._by_id.get(session_id)
        if session is not None:
            session.cells.pop(kernel, None)
            session.cell_since = min(session.cells.values(), default=None)
            session.last_used = self._clock()

    def drop_notebook(self, session_id: str, notebook: str) -> bool:
        """The notebook leaves the container (its kernel was closed). True
        when it was there and others stay; False when there is no such
        notebook or it was the last one (the caller stops the container)."""
        session = self._by_id.get(session_id)
        if session is None or len(session.kernels) < 2:
            return False
        return session.kernels.pop(notebook, None) is not None

    # -- upkeep -----------------------------------------------------------

    async def reap(self) -> None:
        """
        Stop what ended, ran too long, grew old or sat idle. Each session is
        handled on its own: an engine error for one is logged and the others
        are still looked at.
        """
        now = self._clock()
        # every session on its own and at the same time: one slow call of
        # the engine holds up that session only
        await asyncio.gather(
            *(self._reap_guarded(s, now) for s in self.sessions())
        )

    async def _reap_guarded(self, session: Session, now: float) -> None:
        try:
            await self._reap_one(session, now)
        except Exception as error:
            log.warning("reap of session %s failed: %s", session.id, error)

    async def _reap_one(self, session: Session, now: float) -> None:
        limits = session.limits
        if session.state == "stopping":
            await self.stop(session.id, session.stop_reason or "died")
            return
        # what needs no word from the engine comes first, so the socket of
        # a session whose lease is over closes at once
        if session.lease_until is not None and now > session.lease_until:
            # the panel did not vouch for the person: revoked, not idle
            await self.stop(session.id, "lease")
        elif now - session.started > limits.age_seconds:
            await self.stop(session.id, "age")
        elif session.cell_since is not None and (
            now - session.cell_since > limits.cell_seconds + self._cell_grace
        ):
            await self.stop(session.id, "timeout")
        elif session.cell_since is None and (
            now - session.last_used > limits.idle_seconds
        ):
            await self.stop(session.id, "idle")
        else:
            state = await asyncio.wait_for(
                self._executor.status(session.handle),
                self._config.engine_seconds,
            )
            if state.state != "running":
                await self.stop(session.id, "died")

    async def cleanup(self) -> list[str]:
        """Remove this runner's containers that no session owns."""
        if self._starting:
            return []  # a container that is being made has no session yet
        found = await self._executor.list_labeled(*NOTEBOOK_LABEL)
        removed: list[str] = []
        for info in found:
            if self._starting:
                return removed
            owned = {s.handle for s in self._by_id.values()}
            mine = info.labels.get("beanie.runner") == self._config.runner_id
            if mine and info.id not in owned:
                try:
                    await self._executor.stop(info.id)
                except Exception as error:
                    log.warning(
                        "cannot remove the orphan %s: %s", info.id, error
                    )
                    continue
                removed.append(info.id)
        return removed
