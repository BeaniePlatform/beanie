"""
The relay of the direct notebook: a byte copier from the unix socket of
one session to ONE database target that the operator named.

The container of a session has no network. Its only way out is one socket
file, and what comes in there goes to the database and nothing else. The
relay does not read the protocol of the database: a protocol aware proxy is a
bigger thing to attack than a loop that copies bytes. The target comes from
the config of the operator; the container sends no address, so it cannot ask
for another one.

Where a target has several hosts (the members of a replica set, or what an
`mongodb+srv` name lists), the connections take them in turns and skip a host
that does not answer. For a login that can only read this is enough: the
driver is told `directConnection=true` and `readPreference=secondaryPreferred`
and reads from whichever member the relay found.

With `tls=True` the relay itself opens TLS to the target, asks for the name of
the host (SNI) and checks the certificate, so the container talks plain
bytes over the socket and a service that needs a name (Atlas) is happy.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import itertools
import logging
import os
import re
import socket
import ssl
import stat
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from beanie._sliding import SlidingCount
from beanie.exceptions import ContainerError

log = logging.getLogger("beanie.notebook.relay")

SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CONNECT_SECONDS = 5.0
CHUNK = 65536
# A client of the driver holds three connections that sit idle (the monitor, the
# round trip monitor, the pool) and one more for each query that runs at the
# same time: a share below four makes `ping` fail.
MIN_SHARE = 4
PER_SECOND = 20  # new connections per second of one session
IDLE_SECONDS = 600.0  # a connection that moves no byte either way
SUMMARY_SECONDS = 1.0  # at most one line of the log per session

Handler = Callable[
    [asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]
]


async def _shut(writer: asyncio.StreamWriter) -> None:
    """Close a writer and wait until it is closed (a writer that is only
    closed leaves its transport to the garbage collector)."""
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()


@dataclass(frozen=True)
class Target:
    """Where the relay sends the bytes: hosts in turn, with or without TLS."""

    hosts: tuple[tuple[str, int], ...]
    tls: bool = False
    tls_ca: str | None = None
    tls_client_pem: str | None = None
    server_name: str | None = None

    def __post_init__(self) -> None:
        if not self.hosts:
            raise ContainerError(
                "the relay has no target",
                "runner",
                hint="Give the host and port of the database.",
            )
        for host, port in self.hosts:
            if not host or not 0 < port < 65536:
                raise ContainerError(
                    f"{host}:{port} is not a host and a port",
                    "runner",
                    hint="Use `host:port`.",
                )
        if not self.tls and (
            self.tls_ca or self.tls_client_pem or self.server_name
        ):
            raise ContainerError(
                "the TLS options are set but TLS is off",
                "runner",
                hint="Turn TLS on, or remove the TLS options.",
            )


def _safe(text: str) -> str:
    """A name for the log: control characters and line ends are escaped, so a
    person called `x\nrelay opened session=...` cannot forge a line."""
    return ascii(text)[1:-1][:120]


@dataclass
class SessionStats:
    """What the relay counted for one session (never any content)."""

    person: str
    opened: int = 0
    refused: int = 0
    failed: int = 0
    active: int = 0
    bytes_in: int = 0  # from the container to the database
    bytes_out: int = 0  # from the database to the container
    started: float = field(default_factory=time.monotonic)
    # the rate of new connections, and what is told in the next summary line
    recent: SlidingCount = field(default_factory=lambda: SlidingCount(1.0))
    closed_since: int = 0
    refused_since: int = 0
    failed_since: int = 0
    in_since: int = 0
    out_since: int = 0
    refusal_reason: str = ""
    last_error: str = ""
    reported: float = 0.0


class _Session:
    def __init__(self, relay: Relay, session_id: str, person: str) -> None:
        self.relay = relay
        self.id = session_id
        self.stats = SessionStats(person)
        self.tasks: set[asyncio.Task[None]] = set()
        self.writers: set[asyncio.StreamWriter] = set()
        self.server: asyncio.Server | None = None
        self.path: Path | None = None
        self.closing = False

    def _turned_away(self) -> str | None:
        """Why this connection is not taken, or None."""
        stats, relay = self.stats, self.relay
        if self.closing:
            return "closing"
        if stats.active >= relay.per_session or relay.active >= relay.total:
            return "too many"
        # a fair share: every session can always get `reserve` connections,
        # however many another one holds
        reserve = relay.reserve
        sessions = relay.sessions()
        others = sum(
            max(0, reserve - other.stats.active)
            for other in sessions
            if other is not self
        )
        # and for the sessions that have not come yet: a late one finds its
        # share still there, however many earlier ones are at their cap
        others += reserve * max(0, relay.max_sessions - len(sessions))
        if stats.active >= reserve and relay.active + others >= relay.total:
            return "no share left"
        if stats.recent.count() >= relay.per_second:
            return "too fast"
        stats.recent.add()
        return None

    def report(self, *, force: bool = False) -> None:
        """One line for what happened since the last one: a cell that opens
        and closes connections in a loop makes one line a second, not one per
        connection."""
        stats = self.stats
        now = time.monotonic()
        busy = stats.closed_since or stats.refused_since or stats.failed_since
        if not busy or (
            not force and now - stats.reported < self.relay.summary_seconds
        ):
            return
        level = (
            logging.WARNING
            if stats.refused_since or stats.failed_since
            else logging.INFO
        )
        log.log(
            level,
            "relay session=%s person=%s closed=%d refused=%d refusal_reason=%s "
            "failed=%d bytes_in=%d bytes_out=%d last_error=%s",
            self.id,
            _safe(stats.person),
            stats.closed_since,
            stats.refused_since,
            _safe(stats.refusal_reason) if stats.refused_since else "",
            stats.failed_since,
            stats.in_since,
            stats.out_since,
            _safe(stats.last_error) if stats.failed_since else "",
        )
        stats.closed_since = stats.refused_since = stats.failed_since = 0
        stats.in_since = stats.out_since = 0
        stats.refusal_reason = ""
        stats.last_error = ""
        stats.reported = now

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        stats, relay = self.stats, self.relay
        reason = self._turned_away()
        if reason is not None:
            stats.refused += 1
            stats.refused_since += 1
            stats.refusal_reason = reason
            self.report()
            await _shut(writer)
            return
        stats.active += 1
        relay.active += 1
        before = (stats.bytes_in, stats.bytes_out)
        self.writers.add(writer)
        task = asyncio.current_task()
        if task is not None:
            self.tasks.add(task)
        target: asyncio.StreamWriter | None = None
        try:
            connected = await relay.connect()
            if connected is None:
                stats.failed += 1
                stats.failed_since += 1
                stats.last_error = relay._pop_error()
                return
            target_reader, target = connected
            self.writers.add(target)
            stats.opened += 1
            await self._copy(reader, writer, target_reader, target)
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            stats.active -= 1
            relay.active -= 1
            for each in (writer, target):
                if each is not None:
                    self.writers.discard(each)
                    await _shut(each)
            current = asyncio.current_task()
            if current is not None:
                self.tasks.discard(current)
            stats.closed_since += 1
            stats.in_since += stats.bytes_in - before[0]
            stats.out_since += stats.bytes_out - before[1]
            self.report()

    async def _copy(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        target_reader: asyncio.StreamReader,
        target: asyncio.StreamWriter,
    ) -> None:
        moved = [time.monotonic()]  # when a byte last went either way
        up = asyncio.create_task(self._pipe(reader, target, "in", moved))
        down = asyncio.create_task(
            self._pipe(target_reader, writer, "out", moved)
        )
        try:
            await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for each in (up, down):
                each.cancel()
            await asyncio.gather(up, down, return_exceptions=True)

    async def _pipe(
        self,
        source: asyncio.StreamReader,
        sink: asyncio.StreamWriter,
        direction: str,
        moved: list[float],
    ) -> None:
        idle = self.relay.idle_seconds
        try:
            while True:
                left = idle - (time.monotonic() - moved[0])
                if left <= 0:
                    return  # nothing moved either way for too long
                try:
                    data = await asyncio.wait_for(source.read(CHUNK), left)
                except TimeoutError:
                    continue  # the other direction may have moved: look again
                if not data:
                    return
                moved[0] = time.monotonic()
                sink.write(data)
                await sink.drain()
                if direction == "in":
                    self.stats.bytes_in += len(data)
                else:
                    self.stats.bytes_out += len(data)
        except (ConnectionError, OSError):
            return


class Relay:
    """The sessions of one runner and the one target they share."""

    def __init__(
        self,
        target: Target,
        directory: Path | None = None,
        *,
        per_session: int = 16,
        total: int | None = None,
        max_sessions: int = 64,
        per_second: int = PER_SECOND,
        min_share: int = MIN_SHARE,
        idle_seconds: float = IDLE_SECONDS,
        summary_seconds: float = SUMMARY_SECONDS,
    ) -> None:
        self.target = target
        self.directory = directory
        self.per_session = per_session
        # the connections of the whole relay grow with its sessions: every
        # session gets a share of at least `min_share`
        if total is None:
            total = max(128, 8 * max_sessions)
        if total // max(1, max_sessions) < min_share:
            raise ContainerError(
                f"a total of {total} connections is too few for "
                f"{max_sessions} sessions: every session needs at least "
                f"{min_share} (the driver holds three idle and one for each "
                "running query)",
                "limit",
                hint=f"Use a total of at least {min_share * max_sessions}, or "
                "fewer sessions.",
            )
        self.total = total
        self.min_share = min_share
        self.reserve = max(min_share, total // max(1, max_sessions))
        self.max_sessions = max_sessions
        self.per_second = per_second
        self.idle_seconds = idle_seconds
        self.summary_seconds = summary_seconds
        self.active = 0
        self._sessions: dict[str, _Session] = {}
        self._turn = itertools.count()
        self._task_errors: dict[asyncio.Task[object] | None, str] = {}
        self._context = self._make_context() if target.tls else None

    def _make_context(self) -> ssl.SSLContext:
        target = self.target
        try:
            context = ssl.create_default_context(cafile=target.tls_ca)
            if target.tls_client_pem:
                context.load_cert_chain(target.tls_client_pem)
        except (OSError, ssl.SSLError) as error:
            raise ContainerError(
                f"the TLS files of the relay cannot be used: {error}",
                "runner",
                hint="Check the CA file and the client certificate.",
            ) from error
        return context

    async def connect(
        self,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        """A connection to the next host that answers, or None."""
        hosts = self.target.hosts
        first = next(self._turn)
        last_error = ""
        for step in range(len(hosts)):
            host, port = hosts[(first + step) % len(hosts)]
            try:
                return await asyncio.wait_for(
                    asyncio.open_connection(
                        host,
                        port,
                        ssl=self._context,
                        server_hostname=(
                            (self.target.server_name or host)
                            if self._context is not None
                            else None
                        ),
                    ),
                    CONNECT_SECONDS,
                )
            except (OSError, ssl.SSLError, TimeoutError) as error:
                last_error = f"{host}:{port}: {type(error).__name__}: {error}"
                continue
        self._task_errors[asyncio.current_task()] = last_error
        return None

    def _pop_error(self) -> str:
        return self._task_errors.pop(asyncio.current_task(), "")

    # -- sessions ------------------------------------------------------------------

    def _register(self, session_id: str, person: str) -> _Session:
        if not SESSION_ID.fullmatch(session_id):
            raise ContainerError(
                f"{session_id!r} is not a session id",
                "runner",
                hint="Use letters, digits, `_` and `-`, up to 64.",
            )
        if session_id in self._sessions:
            raise ContainerError(
                f"the session {session_id} already has a socket",
                "exists",
                hint="Stop the session first, or use another session id.",
            )
        if len(self._sessions) >= self.max_sessions:
            raise ContainerError(
                "too many sessions use the relay",
                "limit",
                hint="Close a notebook and try again.",
            )
        session = _Session(self, session_id, person)
        self._sessions[session_id] = session
        return session

    def sessions(self) -> list[_Session]:
        return list(self._sessions.values())

    def session_handler(self, session_id: str, person: str) -> Handler:
        """The handler of one session's connections (for a listener)."""
        return self._register(session_id, person).handle

    async def open(self, session_id: str, person: str) -> Path:
        """Make the socket file of a session and listen on it."""
        if sys.platform == "win32":
            raise ContainerError(
                "the relay needs unix sockets, which this system does not "
                "have",
                "engine",
                hint="Run the runner on Linux or macOS.",
            )
        if self.directory is None:
            raise ContainerError(
                "the relay has no folder for its sockets",
                "runner",
                hint="Give the folder of the relay sockets.",
            )
        self._private_folder(self.directory)
        session = self._register(session_id, person)
        path = self.directory / f"{session_id}.sock"
        try:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()  # a link or an old file is removed, never followed
            # the folder is private (0700), so no other user can reach the
            # socket in the moment between its making and the chmod below, and
            # no umask of the process is touched (it is shared with every
            # other task and thread)
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                listener.bind(str(path))
                made = os.lstat(path)
                if (
                    not stat.S_ISSOCK(made.st_mode)
                    or made.st_uid != os.getuid()
                ):
                    raise OSError(
                        errno.EPERM, "the socket is not the one just made"
                    )
                # The parent directory is 0o700 (owned by the runner user), so
                # no other host user can reach the socket. Setting 0o666 on the
                # socket file lets the container user (UID 10001) connect to
                # the bind-mounted socket without requiring root or CAP_CHOWN.
                os.chmod(path, 0o666)
                session.server = await asyncio.start_unix_server(
                    session.handle, sock=listener
                )
            except BaseException:
                listener.close()
                raise
        except OSError as error:
            await self.close(session_id)
            raise ContainerError(
                f"the socket of the session cannot be made: {error.strerror}",
                "engine",
                hint="Check the rights and the free space of the socket folder.",
            ) from error
        session.path = path
        log.info(
            "relay opened session=%s person=%s path=%s",
            session_id,
            _safe(person),
            path,
        )
        return path

    @staticmethod
    def _private_folder(directory: Path) -> None:
        """The folder of the sockets is ours and only ours: made with mode
        0700, and a folder made before with wider modes is closed down (a
        folder of another user, or a link, is refused)."""
        if sys.platform == "win32":
            return
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = os.lstat(directory)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise ContainerError(
                    f"the folder {directory} of the relay sockets is not a "
                    "folder of this user",
                    "engine",
                    hint="Use a folder that the user of the runner owns "
                    "(not a link).",
                )
            if stat.S_IMODE(info.st_mode) != 0o700:
                os.chmod(directory, 0o700)
        except OSError as error:
            raise ContainerError(
                f"the folder {directory} of the relay sockets cannot be "
                f"used: {error.strerror}",
                "engine",
                hint="Use a private folder that the panel may write to.",
            ) from error

    def stats(self, session_id: str) -> SessionStats:
        session = self._sessions.get(session_id)
        if session is None:
            raise ContainerError(
                f"the session {session_id} has no socket",
                "runner",
                hint="Start the notebook again.",
            )
        return session.stats

    async def close(self, session_id: str) -> SessionStats | None:
        """Stop listening, cut every connection, remove the file."""
        session = self._sessions.pop(session_id, None)
        if session is None:
            return None
        session.closing = True
        if session.server is not None:
            session.server.close()
        for writer in list(session.writers):
            transport = writer.transport
            if transport is not None:
                transport.abort()
        tasks = list(session.tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if session.server is not None:
            await session.server.wait_closed()
        if session.path is not None:
            with contextlib.suppress(OSError):
                session.path.unlink()
        stats = session.stats
        session.report(force=True)  # what the last second held
        log.info(
            "relay closed session=%s person=%s opened=%d refused=%d "
            "failed=%d bytes_in=%d bytes_out=%d seconds=%.1f",
            session_id,
            _safe(stats.person),
            stats.opened,
            stats.refused,
            stats.failed,
            stats.bytes_in,
            stats.bytes_out,
            time.monotonic() - stats.started,
        )
        return stats

    async def close_all(self) -> None:
        for session_id in list(self._sessions):
            await self.close(session_id)
