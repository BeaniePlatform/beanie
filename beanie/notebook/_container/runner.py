"""
The notebook runner: the logic of the service that owns the containers.

It joins the session table (limits, lifecycle) with one `Bridge` per container
(the pipe to the supervisor). A container is one person's: each notebook of the
person is a kernel in it. The panel still holds one id for each
notebook (a handle); the runner maps it onto the container and the kernel.
The panel talks to it through a small HTTP layer
(`http.py`); the panel is the only caller and says which person each call is
for. The runner reaches the panel with events through a `PanelEvents` object (the
stop reasons for the journal of the panel). Data does not go through it: a
cell reaches the database by its own login.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from beanie._numbers import number_of
from beanie.exceptions import ContainerError
from beanie.notebook._container.bridge import Bridge, CellResult
from beanie.notebook._container.executor import Executor
from beanie.notebook._container.limits import Limits
from beanie.notebook._container.login import (
    Login,
    check_login,
    client_uri,
)
from beanie.notebook._container.profile import RELAY_SOCKET
from beanie.notebook._container.relay import Relay
from beanie.notebook._container.sessions import (
    PersonLocks,
    RunnerConfig,
    Session,
    SessionTable,
)
from beanie.notebook._kernel.scrub import Scrubber

MAINTAIN_SECONDS = 10.0
EVENT_SECONDS = 5.0  # the panel gets this long for one event
EVENT_QUEUE = 1000
MAX_FAILURES = 100  # words kept for people to read
log = logging.getLogger("beanie.notebook.runner")


@dataclass(frozen=True)
class NamedLogin:
    """One login the runner holds besides its default: the secret string
    (never shown), what it says, and the relay that carries it."""

    uri: str = field(repr=False)
    login: Login
    relay: Relay | Any


@dataclass(frozen=True)
class Handle:
    """What an id of the panel stands for: one notebook of one person, its
    kernel, and the container the kernel lives in."""

    container: str
    person: str
    notebook: str
    kernel: str


@runtime_checkable
class _Closable(Protocol):
    async def close(self) -> None: ...


class PanelEvents(Protocol):
    """What the runner tells the panel."""

    async def event(self, event: dict[str, Any]) -> None:
        """Tell the panel something happened (for its journal)."""


class Runner:
    def __init__(
        self,
        executor: Executor,
        config: RunnerConfig,
        panel: PanelEvents,
        *,
        relay: Relay | Any = None,
        login_uri: str | None = None,
        login_check: Callable[[str], Awaitable[str | None]] = check_login,
        logins: Mapping[str, NamedLogin] | None = None,
        start_timeout: float = 60.0,
        cancel_grace: float = 3.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if config.login is not None and login_uri is None:
            raise ContainerError(
                "config.login requires login_uri so credentials can be scrubbed",
                "login",
                hint="Pass login_uri alongside config.login.",
            )
        self._panel = panel
        self._relay = relay
        self._login_uri = login_uri  # a secret: held here, never shown
        self._login_check = login_check
        self._logins = dict(logins or {})
        self._start_timeout = start_timeout
        self._cancel_grace = cancel_grace
        self._bridges: dict[str, Bridge] = {}  # by id of the container
        # the ids the panel holds; the first notebook of a container has the
        # id of the container
        self._handles: dict[str, Handle] = {}
        # the last words of a session that could not be used, by person
        # and notebook, so the person can read them after it ended
        self._failures: dict[tuple[str, str], str] = {}
        self._maintainer: asyncio.Task[None] | None = None
        # Events for the journal of the panel go through a bounded queue that
        # another task drains: a slow or dead panel never holds up a stop.
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(
            EVENT_QUEUE
        )
        self._drainer: asyncio.Task[None] | None = None
        self.table = SessionTable(
            executor,
            config,
            clock=clock,
            on_stopped=self._stopped,
            relay=relay,
            relays={name: held.relay for name, held in self._logins.items()},
            cell_grace=cancel_grace * 2 + 5,
        )
        # one start or stop at a time for each person: the notebooks of a
        # person share one container, one bridge and one login
        self._locks = PersonLocks()
        self._executor = executor
        self.config = config

    # -- sessions --------------------------------------------------------------

    async def start(
        self,
        person: str,
        notebook: str,
        *,
        image: str = "default",
        limits: Limits | None = None,
        models: str | None = None,
        notebook_limits: dict[str, int] | None = None,
        rights: str | None = None,
        login: str | None = None,
    ) -> dict[str, Any]:
        async with self._locks.of(person):
            return await self._start_locked(
                person,
                notebook,
                image,
                limits,
                models,
                notebook_limits,
                rights,
                login,
            )

    async def _start_locked(
        self,
        person: str,
        notebook: str,
        image: str,
        limits: Limits | None,
        models: str | None,
        notebook_limits: dict[str, int] | None,
        rights: str | None,
        login: str | None,
    ) -> dict[str, Any]:
        uri, held = self._choose_login(login)
        have = self.table.of_person(person)
        if have is not None and have.login != login:
            raise ContainerError(
                "this person has a running notebook with another login",
                "login",
                hint="Stop the other notebooks of the person first.",
            )
        await self._check_login(uri)
        session = await self.table.start(
            person, notebook, image=image, limits=limits, login=login
        )
        kernel = session.kernels[notebook]
        handle = session.id if len(session.kernels) == 1 else _new_handle()
        self._failures.pop(
            (person, notebook), None
        )  # a new start, a new chance
        first = session.id not in self._bridges
        bridge: Bridge | None = None
        try:
            if first:
                bridge = await self._open_bridge(session, uri, held)
            else:
                bridge = self._bridges[session.id]
            bridge.open_kernel(kernel)
            await self._give(
                bridge, notebook_limits, rights, models, session, held
            )
            # the lease starts now: the panel gets the id with the answer
            if self.table.get(session.id, person) is None:
                raise self._gone()  # the container ended while it started
            self.table.renew(session.id, person)
        except BaseException:
            if first:
                try:
                    await self.table.stop(session.id, "error")
                except Exception as stop_error:
                    log.warning(
                        "rollback stop failed for session %s: %s",
                        session.id,
                        stop_error,
                    )
            else:
                self.table.drop_notebook(session.id, notebook)
                if bridge is not None:
                    await bridge.close_kernel(kernel)
            raise
        self._handles[handle] = Handle(session.id, person, notebook, kernel)
        # The start is in the journal already: the panel writes it BEFORE it
        # asks for the container, and does not ask when it cannot.
        return self.describe(handle)

    async def _open_bridge(
        self, session: Session, uri: str | None, held: Login | None
    ) -> Bridge:
        channel = await self._executor.attach(session.handle)
        bridge = Bridge(
            channel,
            on_stop=lambda reason: self.table.stop(session.id, reason),
            scrub=self._scrubber(session.id, uri, held),
            cancel_grace=self._cancel_grace,
            on_kernel_stop=lambda kernel, reason: self._kernel_ended(
                session.id, kernel, reason
            ),
        )
        self._bridges[session.id] = bridge
        await bridge.start(self._start_timeout)
        return bridge

    async def _give(
        self,
        bridge: Bridge,
        notebook_limits: dict[str, int] | None,
        rights: str | None,
        models: str | None,
        session: Session,
        held: Login | None,
    ) -> None:
        """What the panel sends with a start goes to the container; it is the
        same for every notebook of a person, so a later start sends it again."""
        if notebook_limits is not None:
            # the numbers of the cuts go first, checked at the door
            await bridge.set_limits(notebook_limits)
        if rights is not None:
            # data of the panel (the rights profile of the role), passed
            # on as it came and never read; before the models and login
            await bridge.set_rights(rights)
        if models is not None:
            # data of the panel, passed on as it came and never read
            await bridge.set_models(models)
        await self._give_login(session.id, bridge, held)

    def _choose_login(
        self, name: str | None
    ) -> tuple[str | None, Login | None]:
        """The string and the parsed form of the login a start asks for
        (None: the default login). A name the runner does not hold is
        refused in words, before anything is made."""
        if name is None:
            if self._login_uri is None and self._logins:
                raise ContainerError(
                    "the runner has no default login, and the start names "
                    "none",
                    "login",
                    hint="Logins of this runner: "
                    + ", ".join(sorted(self._logins))
                    + ".",
                )
            return self._login_uri, self.config.login
        held = self._logins.get(name)
        if held is None:
            known = ", ".join(sorted(self._logins)) or "none"
            raise ContainerError(
                f"the runner has no login named {name!r}",
                "login",
                hint=f"Logins of this runner: {known}.",
            )
        return held.uri, held.login

    async def _check_login(self, uri: str | None) -> None:
        """Ask the server what the login may do, at EVERY open: a login
        that was changed on the server stops working at once. The runner does
        it because the secret lives here; the panel only learns the reason."""
        if uri is None:
            return
        problem = await self._login_check(uri)
        if problem is not None:
            raise ContainerError(
                problem,
                "login",
                hint="The administrator gives the runner a login that can only "
                "read (the read role).",
            )

    def _scrubber(
        self, session_id: str, uri: str | None, login: Login | None
    ) -> Scrubber | None:
        """What keeps the login out of the output, errors and logs of this
        session: the string of the operator, the string of the session, the
        host relay socket path, and the password."""
        socket = self.table.relay_socket(session_id)
        if login is None or socket is None or uri is None:
            return None
        return Scrubber(
            [uri, client_uri(login, session_id, RELAY_SOCKET), socket],
            password=login.password,
        )

    async def _give_login(
        self, session_id: str, bridge: Bridge, login: Login | None
    ) -> None:
        if login is None or self.table.relay_socket(session_id) is None:
            return
        await bridge.set_login(client_uri(login, session_id, RELAY_SOCKET))

    def describe(self, handle: str) -> dict[str, Any]:
        held = self._handles[handle]
        session = self.table.find(held.container, held.person)
        info = (
            self.table.status(held.container, held.person) or {}
            if session is not None
            else {}
        )
        return {
            "session": handle,
            "image": session.image if session is not None else "",
            **info,
            "notebook": held.notebook,
        }

    def _gone(self) -> ContainerError:
        return ContainerError(
            "the notebook process ended; start it again",
            "gone",
            hint="Start the notebook again.",
        )

    def _stopping(self) -> ContainerError:
        return ContainerError(
            "the notebook container is still stopping",
            "stopping",
            hint="Wait for the runner to finish stopping the container, "
            "then start it again.",
        )

    def _mine(self, handle: str, person: str) -> tuple[Session, Handle]:
        held = self._handles.get(handle)
        if held is None or held.person != person:
            raise self._gone()
        session = self.table.find(held.container, person)
        if session is None:
            raise self._gone()
        if session.state == "stopping":
            raise self._stopping()
        return session, held

    def status(self, handle: str, person: str) -> dict[str, Any]:
        held = self._handles.get(handle)
        session = (
            self.table.find(held.container, person)
            if held is not None and held.person == person
            else None
        )
        if session is None:
            raise self._gone()
        if session.state == "running":
            self.table.touch(session.id)
        return self.describe(handle)

    def sessions_of(self, person: str) -> list[dict[str, Any]]:
        return [
            self.describe(handle)
            for handle, held in list(self._handles.items())
            if held.person == person
            and self.table.find(held.container, person) is not None
        ]

    async def stop(
        self, handle: str, person: str, reason: str = "stop"
    ) -> None:
        held = self._handles.get(handle)
        if held is None or held.person != person:
            return
        async with self._locks.of(person):
            session = self.table.find(held.container, person)
            if session is None or handle not in self._handles:
                return
            if session.state == "stopping":
                await self.table.stop(held.container, reason)
            elif self.table.drop_notebook(session.id, held.notebook):
                bridge = self._bridges.get(session.id)
                if bridge is not None:
                    await bridge.close_kernel(held.kernel)
                await self._notebook_ended(handle, session, reason)
            else:
                await self.table.stop(held.container, reason)

    def renew(self, handle: str, person: str) -> None:
        """The panel vouches for the person: the lease of the container runs
        on (one notebook is enough). A notebook that is gone is an error the
        panel reads as "ended"."""
        held = self._handles.get(handle)
        if held is None or not self.table.renew(held.container, person):
            raise self._gone()

    async def _kernel_ended(
        self, container: str, kernel: str, reason: str
    ) -> None:
        """The bridge ended one kernel (a cell ran too long): that notebook
        goes, the others of the person stay."""
        for handle, held in list(self._handles.items()):
            if held.container == container and held.kernel == kernel:
                session = self.table.get(container, held.person)
                if session is not None and self.table.drop_notebook(
                    container, held.notebook
                ):
                    await self._notebook_ended(handle, session, reason)

    async def _notebook_ended(
        self, handle: str, session: Session, reason: str
    ) -> None:
        held = self._handles.pop(handle)
        await self._tell("notebook_stop", session, held, handle, reason=reason)

    async def stop_person(self, person: str, reason: str = "signout") -> None:
        async with self._locks.of(person):
            await self.table.stop_person(person, reason)

    def _remember(self, person: str, notebook: str, text: str) -> None:
        self._failures.pop((person, notebook), None)  # kept again: the newest
        self._failures[person, notebook] = text
        while len(self._failures) > MAX_FAILURES:
            del self._failures[next(iter(self._failures))]  # the oldest

    def failures_of(self, person: str) -> list[dict[str, str]]:
        """The words of the sessions of this person that could not be used."""
        return [
            {"notebook": notebook, "text": text}
            for (who, notebook), text in self._failures.items()
            if who == person
        ]

    async def _stopped(self, session: Session, reason: str) -> None:
        bridge = self._bridges.pop(session.id, None)
        handles = [
            (handle, held)
            for handle, held in self._handles.items()
            if held.container == session.id
        ]
        if bridge is not None:
            if bridge.failure:
                for _, held in handles:
                    self._remember(
                        session.person, held.notebook, bridge.failure
                    )
            await bridge.close()
        for handle, held in handles:
            del self._handles[handle]
            await self._tell(
                "notebook_stop", session, held, handle, reason=reason
            )

    async def _tell(
        self,
        kind: str,
        session: Session,
        held: Handle,
        handle: str,
        **detail: Any,
    ) -> None:
        event = {
            "event": kind,
            "session": handle,
            "person": session.person,
            "notebook": held.notebook,
            **detail,
        }
        if self._drainer is None or self._drainer.done():
            self._drainer = asyncio.create_task(self._drain())
        try:
            self._events.put_nowait(event)
        except asyncio.QueueFull:
            log.warning("the event queue is full: %s dropped", kind)

    async def _drain(self) -> None:
        while True:
            event = await self._events.get()
            try:
                await asyncio.wait_for(self._panel.event(event), EVENT_SECONDS)
            except Exception as error:
                log.warning(
                    "the panel did not take the event %s: %s",
                    event.get("event"),
                    error,
                )
            finally:
                self._events.task_done()

    # -- cells -----------------------------------------------------------------

    async def run(
        self,
        handle: str,
        person: str,
        cell: str,
        code: str,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        session, held = self._mine(handle, person)
        bridge = self._bridges.get(session.id)
        if bridge is None:
            raise self._gone()
        allowed = session.limits.cell_seconds
        if timeout is not None:
            given = number_of(timeout)
            if given is None or given <= 0:
                raise ContainerError(
                    "timeout must be a number above zero",
                    "request",
                    hint="Give a timeout in seconds above zero, or leave it out.",
                )
            seconds = min(given, allowed)
        else:
            seconds = allowed
        result = await bridge.run(
            cell,
            code,
            seconds,
            held.kernel,
            on_started=lambda: self.table.cell_started(
                session.id, held.kernel
            ),
            on_ended=lambda: self.table.cell_ended(session.id, held.kernel),
        )
        return _plain(result)

    async def cancel(self, handle: str, person: str) -> None:
        session, held = self._mine(handle, person)
        bridge = self._bridges.get(session.id)
        if bridge is not None:
            await bridge.cancel(held.kernel)

    def output(
        self, handle: str, person: str, cell: str, after: int = 0
    ) -> list[dict[str, Any]]:
        session, held = self._mine(handle, person)
        self.table.touch(session.id)
        bridge = self._bridges.get(session.id)
        return (
            bridge.live(cell, after, held.kernel) if bridge is not None else []
        )

    # -- upkeep ----------------------------------------------------------------

    async def maintain_once(self) -> None:
        """One pass. Each part is guarded: an engine error is logged and the
        next pass tries again, so enforcement never stops for good."""
        for name, step in (
            ("reap", self.table.reap),
            ("cleanup", self.table.cleanup),
        ):
            try:
                await step()
            except Exception as error:
                log.warning("maintenance step %s failed: %s", name, error)

    async def run_forever(self, every: float = MAINTAIN_SECONDS) -> None:
        """Clean up first (a crashed runner left containers), then keep up.
        This loop only ends when it is cancelled."""
        while True:
            try:
                await self.maintain_once()
            except Exception as error:  # a bug in a step: still go on
                log.warning("maintenance pass failed: %s", error)
            await asyncio.sleep(every)

    def start_maintaining(self, every: float = MAINTAIN_SECONDS) -> None:
        self._maintainer = asyncio.create_task(self.run_forever(every))

    async def close(self) -> None:
        if self._maintainer is not None:
            self._maintainer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._maintainer
        await self.table.stop_all("runner")
        for relay in [self._relay, *(h.relay for h in self._logins.values())]:
            if relay is not None:
                await relay.close_all()
        if self._drainer is not None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._events.join(), EVENT_SECONDS)
            self._drainer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._drainer
        if isinstance(self._executor, _Closable):
            await self._executor.close()


def _plain(result: CellResult) -> dict[str, Any]:
    return {
        "status": result.status,
        "outputs": result.outputs,
        "error": result.error,
        "note": result.note,
        "reads": list(result.reads),
    }


def _new_handle() -> str:
    return secrets.token_hex(8)
