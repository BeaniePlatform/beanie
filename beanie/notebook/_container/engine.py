"""
The Docker executor (design note, section 2): one plugin for Docker and for
rootless Podman, because both speak the Docker compatible API on a socket.

It carries out the profile of `ContainerSpec` and adds nothing of its own: the
runner builds the profile and `check_spec` has checked it. The `docker` SDK
is imported when the executor is made, so the rest of Beanie never needs it
(the extra `beanie[notebook]`).

Two thread pools of its own (never the shared pool of asyncio): one for the
engine calls, one for writes to pipes. A container that does not read its pipe
holds a pipe thread for a short time; it can never starve `stop`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import (
    CancelledError as FutureCancelledError,
)
from concurrent.futures import (
    Future,
    ThreadPoolExecutor,
)
from typing import Any, TypeVar

from beanie._optional import install_command, missing
from beanie.exceptions import ContainerError, MissingDependencyError
from beanie.notebook._container.executor import (
    Channel,
    ContainerInfo,
    Executor,
)
from beanie.notebook._container.profile import (
    RELAY_SOCKET,
    ContainerSpec,
    check_spec,
)

log = logging.getLogger("beanie.notebook.engine")
LINE_LIMIT = 2_000_000  # a line longer than this is cut; the bridge refuses it
FRAME_CAP = 4_000_000  # a frame bigger than this ends the pipe
PIECE = 4096
QUEUE_SIZE = 8
STOP_SECONDS = 5
# how long stop() waits for a removal that the engine already runs (a second
# stop, or the engine itself), and the pause between two looks
REMOVAL_WAIT = 5.0
REMOVAL_POLL = 0.1
WRITE_SECONDS = 10.0  # a container that does not read its pipe is ended
ENGINE_THREADS = 32
PIPE_THREADS = 64
RUNNING = {"running", "restarting", "paused"}
_T = TypeVar("_T")


def create_arguments(spec: ContainerSpec) -> dict[str, Any]:
    """The arguments of `containers.create` for a profile, as plain data."""
    arguments: dict[str, Any] = {
        "image": spec.image,
        "command": list(spec.command) or None,
        "name": spec.name,
        "labels": dict(spec.labels),
        "user": spec.user,
        "network_mode": spec.network,
        "cap_drop": list(spec.cap_drop),
        "cap_add": list(spec.cap_add) or None,
        "security_opt": [
            *spec.security_opt,
            f"seccomp={spec.seccomp}",
        ],
        "read_only": spec.read_only,
        "tmpfs": dict(spec.tmpfs),
        "shm_size": spec.shm_bytes,
        "mem_limit": spec.memory_bytes,
        "memswap_limit": spec.memory_swap_bytes,
        "nano_cpus": int(spec.cpus * 1_000_000_000),
        "pids_limit": spec.pids_limit,
        "ipc_mode": spec.ipc,
        "pid_mode": "" if spec.pid == "private" else spec.pid,
        "devices": list(spec.devices),
        "init": spec.init,
        "privileged": spec.privileged,
        "runtime": spec.runtime,
        "environment": dict(spec.env),
        "stdin_open": True,
        "tty": False,
        "detach": True,
    }
    volumes: dict[str, dict[str, str]] = {
        host: {"bind": target, "mode": "ro"} for host, target in spec.mounts
    }
    if spec.relay_socket is not None:
        # the one thing of the host a container sees, and only to read it
        # (a socket needs no write on the mount to be connected to)
        volumes[spec.relay_socket] = {"bind": RELAY_SOCKET, "mode": "ro"}
    if volumes:
        arguments["volumes"] = volumes
    return arguments


def ulimits(spec: ContainerSpec) -> list[tuple[str, int, int]]:
    return [
        ("nofile", spec.nofile, spec.nofile),
    ]


def _state(raw: str) -> str:
    return "running" if raw in RUNNING else "exited"


def _not_found(error: Exception) -> bool:
    import docker.errors

    return isinstance(error, docker.errors.NotFound)


def _is_gone(client: Any, handle: str) -> bool:
    """True when the engine does not know the container any more; any other
    error of the engine is raised."""
    try:
        client.containers.get(handle)
    except Exception as error:
        if _not_found(error):
            return True
        raise
    return False


def _wait_until_gone(client: Any, handle: str) -> bool:
    """Wait while the engine removes the container; True when it is gone."""
    deadline = time.monotonic() + REMOVAL_WAIT
    while time.monotonic() < deadline:
        if _is_gone(client, handle):
            return True
        time.sleep(REMOVAL_POLL)
    return False


def _remove(client: Any, container: Any, handle: str) -> bool:
    """Remove the container (two tries). True when the engine says it is gone
    already; False when the remove call went through."""
    for attempt in (1, 2):
        try:
            container.remove(force=True, v=True)
            return False
        except Exception as error:
            if _not_found(error):
                return True
            if "already in progress" in str(error):
                # the engine removes it now: wait until it is gone
                if _wait_until_gone(client, handle):
                    return True
                raise
            if attempt == 2:
                raise
    return False


class DockerExecutor(Executor):
    def __init__(
        self,
        socket: str | None = None,
        *,
        client: Any = None,
        relay_directory: str | None = None,
    ) -> None:
        self._socket = socket
        self._relay_directory = relay_directory
        self._client = client
        self._client_lock = threading.Lock()
        self._stop_timeouts: dict[str, int] = {}
        self._calls = ThreadPoolExecutor(ENGINE_THREADS, "beanie-engine")
        self._pipes = ThreadPoolExecutor(PIPE_THREADS, "beanie-pipe")
        self._closed = False

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with self._client_lock:
            client = self._client
            self._client = None
        if client is not None:
            try:
                client.close()
            except Exception as error:
                log.warning("container engine client close failed: %s", error)
        self._calls.shutdown(wait=False, cancel_futures=True)
        self._pipes.shutdown(wait=False, cancel_futures=True)

    async def _run(self, function: Callable[[], _T]) -> _T:
        return await asyncio.get_running_loop().run_in_executor(
            self._calls, function
        )

    # -- the engine --------------------------------------------------------

    def _engine(self) -> Any:
        client = self._client
        if client is None:
            try:
                import docker
            except ImportError as error:
                problem = (
                    missing(error, extra="notebook")
                    if isinstance(error, ModuleNotFoundError)
                    else error
                )
                if isinstance(problem, MissingDependencyError):
                    raise ContainerError(
                        "the Docker SDK is not installed",
                        "engine",
                        hint=problem.beanie_hint,
                    ) from error
                raise ContainerError(
                    f"the Docker SDK cannot be imported: {problem}",
                    "engine",
                    hint=f"Reinstall it: {install_command('notebook')}.",
                ) from error
            with self._client_lock:
                if self._client is None:
                    self._client = (
                        docker.DockerClient(base_url=self._socket)
                        if self._socket
                        else docker.from_env()
                    )
                client = self._client
        return client

    def _wrap(self, error: Exception) -> ContainerError:
        # The text of the engine can name paths, versions and cgroups: it goes
        # to the log of the runner; the person gets a fixed sentence.
        log.warning(
            "container engine error: %s: %s", type(error).__name__, error
        )
        import docker.errors

        if isinstance(error, docker.errors.ImageNotFound):
            return ContainerError(
                "the notebook image is not on this machine",
                "engine",
                hint="The administrator pulls it first, for example "
                "`docker pull <image>` (or `podman pull`).",
            )
        if isinstance(
            error, (docker.errors.APIError, docker.errors.ContainerError)
        ):
            return ContainerError(
                "the engine refused the container",
                "engine",
                hint="Read the log of the container engine and check that it runs.",
            )
        return ContainerError(
            "the container engine cannot be reached",
            "engine",
            hint="The administrator checks that the socket exists and that "
            "the runner user may use it (rootless Docker: DOCKER_HOST, "
            "rootless Podman: `podman system service`).",
        )

    # -- the five calls ----------------------------------------------------

    async def start(self, spec: ContainerSpec) -> str:
        check_spec(
            spec,
            require_digest=False,
            relay_directory=self._relay_directory,
        )

        def go() -> str:
            client = self._engine()
            from docker.types import (  # `_engine` found the SDK
                LogConfig,
                Ulimit,
            )

            arguments = create_arguments(spec)
            arguments["ulimits"] = [
                Ulimit(name=n, soft=s, hard=h) for n, s, h in ulimits(spec)
            ]
            arguments["log_config"] = LogConfig(
                type=LogConfig.types.JSON,
                config={"max-size": spec.log_max_size, "max-file": "1"},
            )
            image = arguments.pop("image")
            command = arguments.pop("command")
            container = client.containers.create(image, command, **arguments)
            try:
                container.start()
            except Exception:
                with contextlib.suppress(Exception):
                    container.remove(force=True, v=True)
                raise
            handle = str(container.id)
            self._stop_timeouts[handle] = spec.stop_timeout
            return handle

        try:
            return await self._run(go)
        except ContainerError:
            raise
        except Exception as error:
            raise self._wrap(error) from error

    async def stop(self, handle: str) -> None:
        """Stop and remove the container, and make sure it is gone: when the
        engine would not, this raises, so the runner keeps the session and
        tries again (a container never goes on quietly)."""

        def go() -> None:
            client = self._engine()
            try:
                container = client.containers.get(handle)
            except Exception as error:
                if _not_found(error):
                    return
                raise
            stop_timeout = self._stop_timeouts.pop(handle, STOP_SECONDS)
            with contextlib.suppress(Exception):
                container.stop(timeout=stop_timeout)
            if _remove(client, container, handle) or _is_gone(client, handle):
                return
            raise ContainerError(
                "the container is still there after remove",
                "engine",
                hint="Remove the container by hand with the container engine, then try again.",
            )

        try:
            await self._run(go)
        except ContainerError:
            raise
        except Exception as error:
            raise self._wrap(error) from error

    async def status(self, handle: str) -> ContainerInfo:
        def go() -> ContainerInfo:
            client = self._engine()
            try:
                container = client.containers.get(handle)
            except Exception as error:
                if _not_found(error):
                    return ContainerInfo(handle, {}, "gone")
                raise
            return ContainerInfo(
                handle,
                dict(container.labels or {}),
                _state(str(container.attrs["State"]["Status"])),
            )

        try:
            return await self._run(go)
        except ContainerError:
            raise
        except Exception as error:
            raise self._wrap(error) from error

    async def list_labeled(
        self, label: str, value: str
    ) -> list[ContainerInfo]:
        def go() -> list[ContainerInfo]:
            found = self._engine().containers.list(
                all=True, filters={"label": f"{label}={value}"}
            )
            return [
                ContainerInfo(
                    str(c.id),
                    dict(c.labels or {}),
                    _state(str(c.attrs["State"]["Status"])),
                )
                for c in found
            ]

        try:
            return await self._run(go)
        except ContainerError:
            raise
        except Exception as error:
            raise self._wrap(error) from error

    async def attach(self, handle: str) -> Channel:
        def go() -> Any:
            container = self._engine().containers.get(handle)
            return container.attach_socket(
                params={"stdin": 1, "stdout": 1, "stream": 1}
            )

        try:
            sock = await self._run(go)
        except ContainerError:
            raise
        except Exception as error:
            raise self._wrap(error) from error
        return DockerChannel(sock, asyncio.get_running_loop(), self._pipes)


def read_frames(
    sock: Any, cap: int = FRAME_CAP
) -> Iterator[tuple[int, bytes]]:
    """
    The frames of the attach stream, in pieces of a few kilobytes. A frame
    declares its size in its header; the size of one frame is capped, so a
    broken or hostile image cannot make the runner allocate gigabytes (the
    reading stops with an error and the pipe ends).
    """
    from docker.utils.socket import next_frame_header, read

    while True:
        stream, length = next_frame_header(sock)
        if stream == -1:  # the end of the stream
            return
        if length > cap:
            raise ContainerError(
                f"a frame of {length} bytes is over the cap ({cap} bytes)",
                "protocol",
                hint="Restart the notebook session.",
            )
        left = length
        while left > 0:
            data = read(sock, min(left, PIECE))
            if not data:
                return
            left -= len(data)
            yield stream, data


class DockerChannel(Channel):
    """The attach stream of a container as lines.

    The stream has frames (a header with the stream and the size, then bytes)
    because the container has no tty; only standard output is read, and the
    frames are cut into lines. A reader thread fills a small queue: when the
    bridge is slow the thread waits, and the container waits behind it."""

    def __init__(
        self,
        sock: Any,
        loop: asyncio.AbstractEventLoop,
        pool: ThreadPoolExecutor | None = None,
        write_seconds: float = WRITE_SECONDS,
    ) -> None:
        self._sock = sock
        self._loop = loop
        self._owns_pool = pool is None
        self._pool = (
            pool if pool is not None else ThreadPoolExecutor(2, "beanie-pipe")
        )
        self._write_seconds = write_seconds
        self._queue: asyncio.Queue[bytes | ContainerError | None] = (
            asyncio.Queue(QUEUE_SIZE)
        )
        self._closed = False
        self._stop_event = threading.Event()
        self._put_lock = threading.Lock()
        self._pending_put: Future[None] | None = None
        threading.Thread(target=self._pump, daemon=True).start()

    def _put(self, item: bytes | ContainerError | None) -> bool:
        with self._put_lock:
            if self._stop_event.is_set() or self._loop.is_closed():
                return False
            future = asyncio.run_coroutine_threadsafe(
                self._queue.put(item), self._loop
            )
            self._pending_put = future
        try:
            future.result()
            return True
        except (FutureCancelledError, RuntimeError):
            return False
        finally:
            with self._put_lock:
                self._pending_put = None

    def _pump(self) -> None:
        buffer = b""
        skipping = False
        sent_error = False
        try:
            for stream, data in read_frames(self._sock):
                if stream != 1:  # only standard output carries the protocol
                    continue
                buffer += data
                while True:
                    cut = buffer.find(b"\n")
                    if cut < 0:
                        break
                    line, buffer = buffer[:cut], buffer[cut + 1 :]
                    if skipping:
                        skipping = False
                        continue
                    if not self._put(line):
                        return
                if len(buffer) > LINE_LIMIT and not skipping:
                    # too long: hand over the start (the bridge refuses it by
                    # size) and drop the rest up to the next newline
                    if not self._put(buffer[: LINE_LIMIT + 2]):
                        return
                    buffer, skipping = b"", True
                elif skipping:
                    buffer = b""
        except ContainerError as error:
            log.warning("the engine stream protocol error: %s", error)
            sent_error = self._put(error)
        except Exception as error:
            # the stream ended or broke: the end of the pipe; a broken stream
            # looks like a normal end to the reader, so the type is logged
            log.debug("the engine stream ended with %s", type(error).__name__)
        finally:
            if not self._stop_event.is_set() and not sent_error:
                with contextlib.suppress(Exception):
                    self._put(None)

    async def read_line(self) -> bytes | None:
        if self._closed and self._queue.empty():
            return None
        item = await self._queue.get()
        if isinstance(item, ContainerError):
            raise item
        return item

    async def write_line(self, line: bytes) -> None:
        raw = getattr(self._sock, "_sock", self._sock)

        def send() -> None:
            raw.sendall(line + b"\n")

        future = self._loop.run_in_executor(self._pool, send)
        try:
            await asyncio.wait_for(future, self._write_seconds)
        except TimeoutError:
            # The container does not read: close the socket, which also
            # frees the thread, and let the session end.
            with contextlib.suppress(Exception):
                self._sock.close()
            raise ContainerError(
                "the notebook container does not read its pipe",
                "gone",
                hint="Start the notebook again.",
            ) from None
        except OSError as error:
            raise ContainerError(
                "the notebook container closed its pipe",
                "gone",
                hint="Start the notebook again.",
            ) from error

    async def close(self) -> None:
        self._closed = True
        self._stop_event.set()
        with self._put_lock:
            pending = self._pending_put
            if pending is not None:
                pending.cancel()
        # the stream of the SDK keeps the HTTP response of the attach call
        # next to the socket: close the response first, or it is left to the
        # garbage collector, which warns that the socket was not closed
        response = getattr(self._sock, "_response", None)
        if response is not None:
            with contextlib.suppress(Exception):
                response.close()
        with contextlib.suppress(Exception):
            self._sock.close()
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)
        if self._owns_pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
