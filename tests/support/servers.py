"""Small real servers for tests: a local HTTP server on a free port and a
port nobody listens on. A failure is a real refused connection."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

LOCALHOST = "127.0.0.1"
FREE_PORT = 0


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


Handler = Callable[[Request], tuple[int, object]]


def closed_url(scheme: str = "http") -> str:
    """The url of a port on localhost with nothing listening on it."""
    return f"{scheme}://{LOCALHOST}:{closed_port()}"


def closed_dsn(database: str, timeout_ms: int = 200) -> str:
    """A MongoDB connection string for `database` on a port nobody listens on;
    the driver gives up after `timeout_ms` milliseconds."""
    return f"{closed_url('mongodb')}/{database}?serverSelectionTimeoutMS={timeout_ms}"


def closed_port() -> int:
    """A port on localhost with nothing listening on it."""
    with socket.socket() as sock:
        sock.bind((LOCALHOST, FREE_PORT))
        port: int = sock.getsockname()[1]
        return port


async def _read_request(reader: asyncio.StreamReader) -> Request:
    head = await reader.readuntil(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    method, path, _ = lines[0].split(" ", 2)
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if line:
            key, _, value = line.partition(":")
            headers[key.strip().lower()] = value.strip()
    body = await reader.readexactly(int(headers.get("content-length", "0")))
    return Request(method, path, headers, body)


@asynccontextmanager
async def http_server(handler: Handler) -> AsyncIterator[str]:
    """A local HTTP server on a free port. `handler(request)` returns the
    status and a JSON-able body. Yields the base url (http://127.0.0.1:<port>).
    Every answer closes the connection."""

    async def serve(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            status, payload = handler(await _read_request(reader))
            body = json.dumps(payload).encode()
            head = (
                f"HTTP/1.1 {status} X\r\ncontent-type: application/json\r\n"
                f"content-length: {len(body)}\r\nconnection: close\r\n\r\n"
            )
            writer.write(head.encode() + body)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(serve, LOCALHOST, FREE_PORT)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"http://{LOCALHOST}:{port}"
    finally:
        server.close()
        await server.wait_closed()


class Relay:
    """A TCP relay between a client and a real server that a test can cut and
    restore: while it is down every connection is closed at once, so the
    server looks unreachable; up again it carries the bytes both ways."""

    def __init__(
        self, target: tuple[str, int], scheme: str = "mongodb"
    ) -> None:
        self.target = target
        self.scheme = scheme
        self.port = 0
        self.is_up = False
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._serve, LOCALHOST, FREE_PORT
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self.down()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def down(self) -> None:
        """Cut: close the open connections and refuse the next ones."""
        self.is_up = False
        for task in list(self._tasks):
            task.cancel()

    def up(self) -> None:
        self.is_up = True

    def dsn(self, options: str) -> str:
        """The connection string of a client that goes through the relay."""
        return f"{self.scheme}://{LOCALHOST}:{self.port}/?{options}"

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if not self.is_up:
            writer.close()
            return
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        upstream: asyncio.StreamWriter | None = None
        try:
            up_reader, upstream = await asyncio.open_connection(*self.target)
            await asyncio.gather(
                _pipe(reader, upstream), _pipe(up_reader, writer)
            )
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            self._tasks.discard(task)
            writer.close()
            if upstream is not None:
                upstream.close()


async def _pipe(
    source: asyncio.StreamReader, sink: asyncio.StreamWriter
) -> None:
    while chunk := await source.read(65536):
        sink.write(chunk)
        await sink.drain()
    sink.close()


@asynccontextmanager
async def relay_to(target: tuple[str, int]) -> AsyncIterator[Relay]:
    """A `Relay` to `target`, down until `up()` is called."""
    relay = Relay(target)
    await relay.start()
    try:
        yield relay
    finally:
        await relay.stop()
