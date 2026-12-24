"""
The notebook in a container: the panel side.

`ContainerProcess` stands where `NotebookProcess` stands (a child process of
the panel) and talks to the notebook RUNNER instead: the code of a cell runs in
a container with no network. The cell reaches the database only through the
socket of its session (the relay) with the login of the operator.
`NotebookGateway` is what the runner calls back for the journal: it writes the
stop of a container into the edit log.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import weakref
from collections.abc import Awaitable, Callable, Iterator
from typing import TYPE_CHECKING, Any

from pymongo.errors import DuplicateKeyError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from beanie._net import is_loopback
from beanie._odm.utils.error_text import with_hint
from beanie._sliding import SlidingCount
from beanie.exceptions import (
    AdminSettingsError,
    ContainerError,
    JournalError,
    NotebookError,
    UsageError,
)
from beanie.notebook._container.http import RunnerClient
from beanie.notebook._container.paths import private_directory_problem
from beanie.notebook._container.pool import RunnerPool
from beanie.notebook._container.token import bearer_matches
from beanie.notebook._kernel import protocol as p
from beanie.notebook._kernel.values import cut_inline
from beanie.notebook._limits import (
    LIMITS,
    NotebookLimits,
    cut_numbers,
)
from beanie.platform.admin._notebook_outputs import OutputPolicy
from beanie.platform.admin._notebook_sessions import ContainerSessionStore
from beanie.platform.admin._notebook_store import NotebookStore
from beanie.platform.admin._notebooks import (
    Notebook,
    NotebookShelf,
    ProcessLike,
    Result,
    clean_error,
    clean_outputs,
)
from beanie.platform.explore._store import NOBODY

if TYPE_CHECKING:
    from beanie.platform.admin._app import AdminState

log = logging.getLogger("beanie.platform.admin.notebook")
EVENTS_ALLOWED = frozenset(
    {"notebook_stop"}
)  # the panel writes the rest itself
CALL_SECONDS = 5.0  # no call of the watch to the runner takes longer
FAILURE_ADVICE = (
    "Change the models so that they hold plain data only, or give the "
    "notebook your own image that holds your application code (see the "
    "notebook documentation)."
)
WATCH_SECONDS = 2.0  # how often the panel checks who still holds the right
# Asked about a person: True while they are signed in and hold the right.
# It is a live look at the accounts, never a cached answer.
RightCheck = Callable[[str | None], Awaitable[bool]]


def _runner_person(owner: str | None) -> str:
    """Wire key for the notebook runner: `NOBODY` (`-`) for local mode (`None`),
    never colliding with any real username."""
    return NOBODY if owner is None else owner


MAX_DELAY = 2.0  # the most a wrong token waits
MAX_WAITING = 20  # wrong tokens that may wait at the same time


class ContainerProcess:
    """One notebook's container, seen from the panel like a process."""

    # the guard in the container tells which collections each cell read
    reads_known = True

    def __init__(
        self,
        owner: str | None,
        client: RunnerClient | RunnerPool,
        gateway: NotebookGateway,
        allowed: RightCheck | None = None,
        models: str | None = None,
        image: str = "default",
        limits: NotebookLimits = LIMITS,
        rights: Callable[[str | None], Awaitable[str]] | None = None,
        login: Callable[[str | None], Awaitable[str | None]] | None = None,
    ) -> None:
        self._limits = limits
        self._rights = rights  # makes the rights profile of the owner
        self._login = login  # the name of the login of the role of the owner
        self.owner = owner
        self._models = models  # the description of the models, or None
        self._image = image  # the key of the image of the runner
        self._allowed = allowed
        self.notebook_id = ""
        self.models: list[str] = []
        self._client = client
        self._gateway = gateway
        self._session: str | None = None
        self._starting = False
        self._stop_asked = False  # a stop came while it was starting

    @property
    def alive(self) -> bool:
        return self._session is not None

    @property
    def session(self) -> str | None:
        return self._session

    async def _check_right(self) -> None:
        """Refuse at once when the person no longer holds the right. Asked at
        every open and before every cell, not once per few minutes."""
        if self._allowed is not None and not await self._allowed(self.owner):
            raise NotebookError(
                "you no longer have the right to use this notebook",
                "right",
                hint="Ask an administrator for the right to the notebook.",
            )

    async def revoke(self) -> None:
        """The right is gone: the runner closes the database socket of the
        session first and kills the container second."""
        session = self._session
        if session is None:
            return
        self._session = None
        await self._gateway.mark_stopped(session)
        try:
            await self._client.stop(
                session, _runner_person(self.owner), "revoked"
            )
        except ContainerError:
            return  # gone already, or the lease ends it

    def _runner_address(self) -> str:
        if isinstance(self._client, RunnerPool):
            return self._client.address_of(_runner_person(self.owner))
        return ""

    async def _resolve_session(self) -> str | None:
        if self._session is not None:
            return self._session
        return await self._gateway.find_session(self.owner, self.notebook_id)

    async def _adopt_existing(self) -> bool:
        existing = await self._gateway.find_session(
            self.owner, self.notebook_id
        )
        if existing is None:
            return False
        try:
            await self._client.status(existing, _runner_person(self.owner))
        except ContainerError as error:
            if error.beanie_code == "gone":
                await self._gateway.mark_stopped(existing)
                return False
            raise
        self._session = existing
        self._gateway.track_local(existing, self)
        await self._gateway.touch_session(existing)
        return True

    async def _adopt_after_exists(self) -> str | None:
        existing = await self._gateway.find_session(
            self.owner, self.notebook_id
        )
        if existing is not None:
            return existing
        sessions = await self._client.sessions(_runner_person(self.owner))
        for item in sessions:
            if item.get("notebook") == self.notebook_id:
                return str(item["session"])
        return None

    def _cut_numbers(self) -> dict[str, int] | None:
        """The numbers for the kernel, or None when they are the defaults: a
        runner or an image of an older build has no `session.limits`, so
        nothing is sent when nothing was changed."""
        numbers = cut_numbers(self._limits)
        return None if numbers == cut_numbers(LIMITS) else numbers

    async def start(self) -> None:
        await self._check_right()
        if await self._adopt_existing():
            return
        # the rights of the role, read now: no profile, no container
        rights = await self._rights(self.owner) if self._rights else None
        login = await self._login(self.owner) if self._login else None
        # The edit log first: a container does not start when its start
        # cannot be written (the runner never writes the start itself).
        entry = await self._gateway.journal_start(self.owner, self.notebook_id)
        self._starting, self._stop_asked = True, False
        try:
            info = await self._client.start(
                _runner_person(self.owner),
                self.notebook_id,
                models=self._models,
                image=self._image,
                notebook_limits=self._cut_numbers(),
                rights=rights,
                login=login,
            )
        except ContainerError as error:
            if error.beanie_code == "exists":
                adopted = await self._adopt_after_exists()
                if adopted is not None:
                    await self._gateway.journal_finish(entry, ok=True)
                    self._session = adopted
                    self._gateway.track_local(adopted, self)
                    return
            await self._gateway.journal_finish(
                entry, ok=False, error=type(error).__name__
            )
            raise
        except BaseException as error:
            await self._gateway.journal_finish(
                entry, ok=False, error=type(error).__name__
            )
            raise
        finally:
            self._starting = False
        session = str(info["session"])
        if self._stop_asked:
            # a stop came while the container was being made: it is ended
            # now, not left to live until idle or age
            self._stop_asked = False
            with contextlib.suppress(ContainerError):
                await self._client.stop(
                    session, _runner_person(self.owner), "stop"
                )
            stopped_error = NotebookError(
                "the notebook was stopped while it started",
                hint="Start the notebook again.",
            )
            await self._gateway.journal_finish(
                entry, ok=False, error=type(stopped_error).__name__
            )
            raise stopped_error
        try:
            await self._gateway.claim_session(
                session,
                self.owner,
                self.notebook_id,
                runner=self._runner_address(),
            )
        except DuplicateKeyError:
            with contextlib.suppress(ContainerError):
                await self._client.stop(
                    session, _runner_person(self.owner), "stop"
                )
            winner = await self._gateway.find_session(
                self.owner, self.notebook_id
            )
            if winner is None:
                await self._gateway.journal_finish(
                    entry, ok=False, error="DuplicateKeyError"
                )
                raise
            await self._gateway.journal_finish(entry, ok=True)
            self._session = winner
            self._gateway.track_local(winner, self)
            return
        await self._gateway.journal_finish(entry, ok=True)
        self._session = session
        self._gateway.track_local(session, self)

    async def run(self, cell_id: str, code: str, timeout: float) -> Result:
        if self._session is None:
            raise NotebookError(
                "the notebook process is not running",
                hint="Start the notebook again.",
            )
        try:
            await self._check_right()
        except NotebookError:
            await self.revoke()
            raise
        session = self._session
        try:
            got = await self._client.run(
                session,
                _runner_person(self.owner),
                cell_id,
                code,
                timeout,
            )
        except ContainerError as error:
            if error.beanie_code == "gone":
                self._session = None
                await self._gateway.mark_stopped(session)
            raise
        status = got.get("status")
        if status in ("timeout", "died"):
            self._session = None
            await self._gateway.mark_stopped(session)
        return Result(
            status if isinstance(status, str) else "error",
            clean_outputs(got.get("outputs"), self._limits),
            clean_error(got.get("error"), self._limits),
            got.get("note") if isinstance(got.get("note"), str) else None,
            p.read_names(got.get("reads")),
        )

    async def send(self, message: dict[str, Any]) -> None:
        if message.get("op") != "cancel":
            return
        session = await self._resolve_session()
        if session is not None:
            try:
                await self._client.cancel(session, _runner_person(self.owner))
            except ContainerError:
                return

    async def kill(self) -> None:
        if self._session is None and self._starting:
            self._stop_asked = True  # ended when it is up (see `start`)
            return
        session = await self._resolve_session()
        if session is None:
            return
        self._session = None
        await self._gateway.mark_stopped(session)
        try:
            await self._client.stop(
                session, _runner_person(self.owner), "stop"
            )
        except ContainerError:
            return  # the runner has no such session any more: that is the aim

    def forget_session(self) -> None:
        """The runner says the session ended."""
        self._session = None


class ContainerNotebooks(NotebookShelf):
    """The notebooks of a panel whose cells run in containers."""

    def __init__(
        self,
        client: RunnerClient | RunnerPool,
        gateway: NotebookGateway,
        *,
        timeout: float = 600.0,
        idle: float = 1800.0,
        allowed: RightCheck | None = None,
        models_text: str | None = None,
        image: str = "default",
        watch_seconds: float = WATCH_SECONDS,
        call_seconds: float = CALL_SECONDS,
        limits: NotebookLimits = LIMITS,
        rights: Callable[[str | None], Awaitable[str]] | None = None,
        login: Callable[[str | None], Awaitable[str | None]] | None = None,
        store: NotebookStore | None = None,
        policy: OutputPolicy | None = None,
        retention_days: int | None = None,
    ) -> None:
        super().__init__(
            self._make_process,
            timeout=timeout,
            idle=idle,
            limits=limits,
            store=store,
            policy=policy,
            retention_days=retention_days,
        )
        self._client = (
            client
            if isinstance(client, RunnerPool)
            else RunnerPool({"": client})
        )
        self._gateway = gateway
        self._allowed = allowed
        self._rights = rights
        self._login = login
        self._models_text = models_text
        self._image = image
        self._watch_seconds = watch_seconds
        self._call_seconds = call_seconds
        self._watcher: asyncio.Task[None] | None = None

    async def open(self) -> None:
        """Start the lease-renewal watcher for this pod's live containers."""
        if self._watcher is None:
            self._watcher = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(self._watch_seconds)
            try:
                await self.check_owners()
            except Exception as error:  # never stop watching for good
                log.warning(
                    "the check of the notebook owners failed: %s", error
                )

    async def check_owners(self) -> None:
        """One pass: for each live container ask whether its person still
        holds the right. If so the lease runs on; if not (or the answer
        cannot be had) the container is revoked. A runner that cannot be
        reached is not fatal: its lease ends the session by itself. Every
        person is looked at on their own and at the same time, and no call
        waits longer than `call_seconds`: one hung call never stops the
        renewal of the others."""
        found = [
            (book, book.process)
            for book in list(self._books.values())
            if isinstance(book.process, ContainerProcess)
            and book.process.session is not None
        ]
        await asyncio.gather(
            *(self._check_one(book.owner, process) for book, process in found)
        )

    async def _check_one(
        self, owner: str | None, process: ContainerProcess
    ) -> None:
        session = process.session
        if session is None:
            return
        try:
            ok = self._allowed is None or await asyncio.wait_for(
                self._allowed(owner), self._call_seconds
            )
        except Exception as error:
            log.warning("the right of a person could not be read: %s", error)
            ok = False
        try:
            if ok:
                await asyncio.wait_for(
                    self._client.renew(session, _runner_person(owner)),
                    self._call_seconds,
                )
                await self._gateway.touch_session(session)
            else:
                await asyncio.wait_for(process.revoke(), self._call_seconds)
        except ContainerError as error:
            if error.beanie_code == "gone":
                process.forget_session()
                await self._gateway.mark_stopped(session)
            else:
                log.warning("the runner did not take the call: %s", error)
        except TimeoutError:
            log.warning("the runner did not answer in time for a lease")

    async def close(self) -> None:
        if self._watcher is not None:
            self._watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watcher
            self._watcher = None
        try:
            await super().close()
        finally:
            await self._client.aclose()

    async def end_session(self, owner: str | None) -> None:
        """A person signed out: end all their containers across every pod."""
        await self._gateway.mark_owner_stopped(owner)
        with contextlib.suppress(ContainerError):
            await self._client.stop_person(_runner_person(owner), "signout")
        for book in self.of(owner):
            await book.close()

    def _make_process(self, owner: str | None) -> ProcessLike:
        return ContainerProcess(
            owner,
            self._client,
            self._gateway,
            self._allowed,
            self._models_text,
            self._image,
            self._limits,
            self._rights,
            self._login,
        )

    def _adopt(self, book: Notebook) -> None:
        process = book.process
        if isinstance(process, ContainerProcess):
            process.notebook_id = book.id

    async def state(self, owner: str | None) -> dict[str, Any]:
        """What the runner says about this person's containers, for the page.
        A runner that does not answer is a sentence, not an error."""
        titles = {book.id: book.title for book in self.of(owner)}
        person = _runner_person(owner)
        try:
            await self._client.health(person)
            listing = await self._client.listing(person)
        except ContainerError as error:
            return {
                "ok": False,
                "problem": with_hint(error),
                "containers": [],
                "failures": [],
            }
        found = listing["sessions"]
        containers = [
            {
                "title": titles.get(
                    str(item.get("notebook")), "a closed notebook"
                ),
                "state": str(item.get("state", "")),
                "busy": bool(item.get("running_cell")),
                "idle_minutes": max(0, int(item.get("idle_left", 0) // 60)),
                "age_minutes": max(0, int(item.get("age_left", 0) // 60)),
            }
            for item in found
        ]
        failures = [
            {
                "title": titles.get(
                    str(item.get("notebook")), "a closed notebook"
                ),
                "text": str(item.get("text", "")),
                "advice": FAILURE_ADVICE,
            }
            for item in listing["failures"]
        ]
        return {
            "ok": True,
            "problem": None,
            "containers": containers,
            "failures": failures,
        }


class NotebookGateway:
    """What the runner calls: the events of a container, for the journal."""

    def __init__(
        self,
        state: AdminState,
        token: str,
        *,
        limits: NotebookLimits = LIMITS,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
        sessions: ContainerSessionStore | None = None,
    ) -> None:
        self._limits = limits
        self._wait = wait
        self._state = state
        self._secret = token.encode()
        self._store = (
            sessions if sessions is not None else self._build_store(state)
        )
        self._local: weakref.WeakValueDictionary[str, ContainerProcess] = (
            weakref.WeakValueDictionary()
        )
        # when wrong tokens came: a flood cannot make it grow without end
        self._failures = SlidingCount(60.0, newest=1000)
        self._waiting = 0  # wrong tokens that wait now

    def track_local(self, session: str, process: ContainerProcess) -> None:
        self._local[session] = process

    @staticmethod
    def _build_store(state: Any) -> ContainerSessionStore | None:
        config = getattr(state, "config", None)
        collection_name = getattr(config, "service_collection", None)
        if not collection_name:
            return None

        async def _database() -> Any:
            if getattr(state, "is_closed", False):
                return None
            ensure = getattr(state, "ensure", None)
            if ensure is not None:
                await ensure(None)
            return state.database

        return ContainerSessionStore(_database, collection_name)

    async def find_session(
        self, owner: str | None, notebook: str
    ) -> str | None:
        if self._store is None:
            return None
        row = await self._store.find_active(owner, notebook)
        return None if row is None else row.session_id

    async def claim_session(
        self,
        session: str,
        owner: str | None,
        notebook: str,
        *,
        runner: str = "",
    ) -> None:
        if self._store is not None:
            await self._store.claim(session, owner, notebook, runner=runner)

    async def touch_session(self, session: str) -> None:
        if self._store is not None:
            await self._store.touch(session)

    async def mark_stopped(self, session: str) -> None:
        self._local.pop(session, None)
        if self._store is not None:
            await self._store.mark_stopped(session)

    async def mark_owner_stopped(self, owner: str | None) -> None:
        if self._store is not None:
            await self._store.mark_owner_stopped(owner)

    async def journal_start(self, owner: str | None, notebook: str) -> Any:
        """Open the start entry of a container before it exists."""
        journal = self._state.journal
        try:
            if journal is None:
                raise JournalError(
                    "the edit log is not available",
                    hint="Configure the edit log (the journal) of the panel.",
                )
            return await journal.begin(
                action="notebook.start",
                collection="",
                doc_ids=[],
                detail={"notebook": notebook},
                user=owner,
            )
        except JournalError as error:
            raise NotebookError(
                "the edit log cannot be written, so the notebook was not "
                "started. " + with_hint(error),
                "journal",
                hint="Fix the edit log (see the text), then start the notebook again.",
            ) from error

    async def journal_finish(
        self, entry: Any, *, ok: bool, error: str | None = None
    ) -> None:
        """Close the start entry of a container after `client.start` ends."""
        journal = self._state.journal
        if journal is None or entry is None:
            return
        await journal.finish(entry, ok=ok, affected=0, error=error)

    # -- the calls ---------------------------------------------------------------

    async def event(self, event: dict[str, Any]) -> None:
        """A stop of a container: one line of the edit log. The person and the
        notebook come from the MongoDB session store, never from the body, and
        only the events the runner may send are taken."""
        journal = self._state.journal
        kind = str(event.get("event", ""))
        if kind not in EVENTS_ALLOWED:
            raise UsageError(
                f"the event {kind!r} is not one the runner sends",
                hint="Update the panel and the runner to the same version of beanie.",
            )
        session_id = str(event.get("session", ""))
        local = self._local.pop(session_id, None)
        if local is not None:
            local.forget_session()
        if getattr(self._state, "is_closed", False):
            return
        who = (
            await self._store.lookup(session_id)
            if self._store is not None
            else None
        )
        await self.mark_stopped(session_id)
        if journal is None:
            return
        reason = cut_inline(
            str(event.get("reason", "")), self._limits.max_reason
        )
        if who is None:
            owner: str | None = None
            detail: dict[str, Any] = {
                "session": session_id,
                "reason": reason,
                "note": "session of an earlier run",
            }
        else:
            owner, notebook = who
            detail = {
                "notebook": notebook,
                "session": session_id,
                "reason": reason,
            }
        entry = await journal.begin(
            action=kind.replace("_", ".", 1),
            collection="",
            doc_ids=[],
            detail=detail,
            user=owner,
        )
        await journal.finish(entry, ok=True, affected=0)

    # -- the HTTP side the runner calls -----------------------------------------
    #
    # Own listener, own small app (see `app` and `serve_gateway`): the public
    # app of the panel does not know these routes at all.

    def app(self) -> Starlette:
        """The one route the runner calls, as an app of its own."""
        return Starlette(
            routes=[
                Route("/_notebook/event", self.handle_event, methods=["POST"]),
            ]
        )

    async def _refusal(self, request: Request) -> Response | None:
        """None when the runner may call; otherwise the answer to give. The
        token is checked FIRST and a good one always passes: only wrong tokens
        are counted and slowed (never blocked), so nobody who can reach the
        listener can shut the runner out."""
        header = request.headers.get("authorization", "")
        if bearer_matches(header, self._secret):
            return None
        self._failures.add()
        host = request.client.host if request.client else "?"
        log.warning("a wrong notebook gateway token from %s", host)
        # Only so many wrong tokens wait at once: a flood cannot pile up
        # sleeping requests (the rest are answered at once).
        if self._waiting < MAX_WAITING:
            self._waiting += 1
            try:
                await self._wait(min(MAX_DELAY, 0.05 * self._failures.count()))
            finally:
                self._waiting -= 1
        return JSONResponse(
            {"error": {"code": -32001, "message": "not allowed"}}, 401
        )

    async def handle_event(self, request: Request) -> Response:
        refusal = await self._refusal(request)
        if refusal is not None:
            return refusal
        try:
            body = await request.json()
        except ValueError:
            return Response(status_code=400)
        if not isinstance(body, dict):
            return Response(status_code=400)
        try:
            await self.event(body)
        except ValueError:
            return Response(status_code=400)
        except JournalError:
            return Response(status_code=503)
        return Response(status_code=204)


def parse_gateway(address: str) -> tuple[str | None, int | None, str | None]:
    """`host:port` on this machine, or `unix:/path`: (host, port, socket)."""
    if address.startswith("unix:"):
        path = address[5:]
        if not path:
            raise AdminSettingsError(
                "notebook_gateway unix: needs a path",
                hint="Write the path after unix:, for example `unix:/run/beanie/gateway.sock`.",
            )
        problem = private_directory_problem(path)
        if problem is not None:
            raise AdminSettingsError(
                f"notebook_gateway: {problem}",
                hint="Use a folder that only you can enter, for example one in "
                "$XDG_RUNTIME_DIR, or chmod 700 it.",
            )
        return None, None, path
    host, _, port = address.rpartition(":")
    host = host.strip("[]")
    if host == "localhost":
        host = "127.0.0.1"
    if not is_loopback(host) or not port.isdigit():
        raise AdminSettingsError(
            f"notebook_gateway {address!r} must be a port on this machine "
            "(127.0.0.1:8401) or a unix socket (unix:/path): the runner "
            "reaches the panel there, and nobody else should",
            hint="Use 127.0.0.1:8401 or unix:/path.",
        )
    port_num = int(port)
    if not 1 <= port_num <= 65535:
        raise AdminSettingsError(
            f"notebook_gateway {address!r} port {port_num} is out of range "
            "(must be between 1 and 65535)",
            hint="Choose a TCP port between 1 and 65535, for example `127.0.0.1:8401`.",
        )
    return host, port_num, None


def _bind_gateway_socket(
    host: str | None, port: int | None, path: str | None, address: str
) -> socket.socket:
    """Bind the gateway listener socket before starting uvicorn so a bind
    failure raises `AdminSettingsError` instead of uvicorn calling `sys.exit`."""
    if path is not None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    else:
        bind_host = host or "127.0.0.1"
        family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        if path is not None:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
            sock.bind(path)
        else:
            sock.bind((host or "127.0.0.1", port or 0))
        sock.listen(128)
        sock.setblocking(False)
    except OSError as error:
        sock.close()
        raise AdminSettingsError(
            f"the notebook gateway could not listen on {address}: {error}",
            hint="Stop the other process on that port, or use another port.",
        ) from error
    return sock


async def _wait_gateway_started(
    server: Any,
    task: asyncio.Task[None],
    sock: socket.socket,
    address: str,
) -> None:
    """Wait until uvicorn reports `started`; on failure close `sock` and raise
    `AdminSettingsError` with the underlying task exception as `__cause__`."""
    while not server.started and not task.done():
        await asyncio.sleep(0.05)
    if not server.started:
        cause: BaseException | None = None
        if task.done() and not task.cancelled():
            cause = task.exception()
        else:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        sock.close()
        raise AdminSettingsError(
            f"the notebook gateway could not listen on {address}",
            hint="Stop the other process on that port, or use another port.",
        ) from cause


async def serve_gateway(
    app: Starlette, address: str
) -> Callable[[], Awaitable[None]]:
    """Start the gateway listener in this process (a second server, not a
    second process) and return the coroutine that stops it."""
    import uvicorn

    class _GatewayServer(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self) -> Iterator[None]:
            # Never overwrite the host application's process signal handlers.
            yield

    host, port, path = parse_gateway(address)
    if path is not None:
        config = uvicorn.Config(
            app, uds=path, log_level="warning", lifespan="off"
        )
    else:
        config = uvicorn.Config(
            app,
            host=host or "127.0.0.1",
            port=port or 0,
            log_level="warning",
            lifespan="off",
        )
    sock = _bind_gateway_socket(host, port, path, address)
    server = _GatewayServer(config)
    task = asyncio.get_running_loop().create_task(server.serve(sockets=[sock]))
    await _wait_gateway_started(server, task, sock, address)

    async def stop() -> None:
        server.should_exit = True
        try:
            await task
        finally:
            sock.close()

    return stop
