"""Feature test (SEC-AUDIT S3-007): every spelling of a loopback host that the
local mode accepts keeps the Host and Origin check of the HTTP transport."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._net import is_loopback
from beanie.notebook._limits import NotebookLimits
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin._security import Protection
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

uvicorn = pytest.importorskip("uvicorn")
server_module = pytest.importorskip("beanie.platform.mcp._server")

SPELLINGS = [
    "127.0.0.2",
    "LOCALHOST",
    "0:0:0:0:0:0:0:1",
    f"::ffff:{LOCALHOST}",
]

LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
HEADERS = {
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}


class Pebble(Document):
    size: int = 0

    class Settings:
        name = "s3_pebbles"


@asynccontextmanager
async def _serve(app: Any) -> AsyncIterator[int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((LOCALHOST, 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host=LOCALHOST, port=port, log_level="error")
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        yield port
    finally:
        server.should_exit = True
        await task
        sock.close()


@pytest.fixture
async def database() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("s3_loopback") as db:
        await init_on(db, Pebble, skip_indexes=True)
        yield db


NAME = "localhost"
NATIVE = [LOCALHOST, NAME, "::1"]


def _authority(host: str, port: int) -> str:
    bracketed = f"[{host}]" if ":" in host else host
    return f"{bracketed}:{port}"


@pytest.mark.parametrize("host", NATIVE + SPELLINGS)
async def test_every_loopback_spelling_keeps_the_host_and_origin_check(
    database: AsyncDatabase[Any], host: str
) -> None:
    assert is_loopback(host)  # the local mode accepts this spelling
    toolbox = Toolbox(
        DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            models={"s3_pebbles": Pebble},
        )
    )
    app = server_module.http_app(toolbox, host=host, allowed_hosts=())
    async with _serve(app) as port, httpx2.AsyncClient(timeout=15) as client:
        url = f"http://{LOCALHOST}:{port}/mcp"
        own = _authority(host, port)
        # positive control: the spelling of the server itself is served
        served = await client.post(
            url, json=LIST_TOOLS, headers={**HEADERS, "host": own}
        )
        assert served.status_code == 200
        bad_host = await client.post(
            url, json=LIST_TOOLS, headers={**HEADERS, "host": "evil.example"}
        )
        assert bad_host.status_code == 421
        # positive controls: a page on this machine is served
        for origin in (
            f"http://{NAME}:{port}",
            f"http://[::1]:{port}",
            f"http://{LOCALHOST}:{port}",
        ):
            on_this_machine = await client.post(
                url,
                json=LIST_TOOLS,
                headers={**HEADERS, "host": own, "origin": origin},
            )
            assert on_this_machine.status_code == 200
        # the SDK checks Host before Origin, so Host must be a good one
        bad_origin = await client.post(
            url,
            json=LIST_TOOLS,
            headers={**HEADERS, "host": own, "origin": "https://evil.example"},
        )
        assert bad_origin.status_code == 403


TRICKS = [
    f"{LOCALHOST}.evil.example",
    "localhost.evil.example",
    f"{LOCALHOST}@evil.example",
    f"evil.example@{LOCALHOST}",
    f"{LOCALHOST}:80@evil.example",
    "127.1",
    "0x7f.0.0.1",
    "[::1]evil.example",
    f"{LOCALHOST}:abc",
    f"{LOCALHOST}:80:80",
    "[::1",
    "[::1]:abc",
    f"{LOCALHOST}/x",
    "::1",
    "",
]


@pytest.mark.parametrize("host_header", TRICKS)
async def test_a_host_that_only_looks_like_loopback_is_refused(
    database: AsyncDatabase[Any], host_header: str
) -> None:
    toolbox = Toolbox(
        DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            models={"s3_pebbles": Pebble},
        )
    )
    app = server_module.http_app(toolbox, host=LOCALHOST, allowed_hosts=())
    async with _serve(app) as port, httpx2.AsyncClient(timeout=15) as client:
        url = f"http://{LOCALHOST}:{port}/mcp"
        refused = await client.post(
            url, json=LIST_TOOLS, headers={**HEADERS, "host": host_header}
        )
        assert refused.status_code == 421


@pytest.mark.parametrize(
    "origin",
    [
        f"http://{LOCALHOST}.evil.example",
        "http://localhost.evil.example:8080",
        f"http://{LOCALHOST}@evil.example",
        f"http://evil.example@{LOCALHOST}",
        "null",
        f"ftp://{LOCALHOST}",
        f"http://{LOCALHOST}:0",
        f"http://{LOCALHOST}/path",
        f"http://{LOCALHOST}?q=1",
        f"http://{LOCALHOST}#frag",
        f"http://{LOCALHOST}:99999",
        "https://evil.example",
    ],
)
async def test_an_origin_that_only_looks_like_loopback_is_refused(
    database: AsyncDatabase[Any], origin: str
) -> None:
    toolbox = Toolbox(
        DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            models={"s3_pebbles": Pebble},
        )
    )
    app = server_module.http_app(toolbox, host=LOCALHOST, allowed_hosts=())
    async with _serve(app) as port, httpx2.AsyncClient(timeout=15) as client:
        url = f"http://{LOCALHOST}:{port}/mcp"
        refused = await client.post(
            url,
            json=LIST_TOOLS,
            headers={
                **HEADERS,
                "host": f"{LOCALHOST}:{port}",
                "origin": origin,
            },
        )
        assert refused.status_code == 403


async def _raw_status(port: int, headers: list[tuple[str, str]]) -> int:
    """The status of a request written by hand (a client library sends one
    Host and one Origin; a raw socket can send two)."""
    body = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
    lines = [b"POST /mcp HTTP/1.1"]
    lines += [f"{k}: {v}".encode("latin-1") for k, v in headers]
    lines += [
        b"content-type: application/json",
        b"accept: application/json, text/event-stream",
        f"content-length: {len(body)}".encode(),
        b"connection: close",
        b"",
        body,
    ]
    reader, writer = await asyncio.open_connection(LOCALHOST, port)
    writer.write(b"\r\n".join(lines))
    await writer.drain()
    first = (await reader.read()).split(b"\r\n", 1)[0].decode()
    writer.close()
    return int(first.split()[1])


async def test_a_request_with_two_host_or_two_origin_headers_is_refused(
    database: AsyncDatabase[Any],
) -> None:
    toolbox = Toolbox(
        DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            models={"s3_pebbles": Pebble},
        )
    )
    app = server_module.http_app(toolbox, host=LOCALHOST, allowed_hosts=())
    async with _serve(app) as port:
        own = ("host", f"{LOCALHOST}:{port}")
        evil = ("host", "evil.example")
        assert await _raw_status(port, [own]) == 200  # control
        assert await _raw_status(port, [evil, own]) == 400
        assert await _raw_status(port, [own, evil]) == 400
        origins = [
            ("origin", "http://evil.example"),
            ("origin", f"http://{NAME}:{port}"),
        ]
        assert await _raw_status(port, [own, *origins]) == 400
        assert await _raw_status(port, [own, *origins[::-1]]) == 400


PARITY_HOSTS = [
    LOCALHOST,
    "localhost",
    "LOCALHOST",
    "[::1]",
    f"[::ffff:{LOCALHOST}]",
    "127.0.0.2",
    "[::1%lo]",
    "[::1%25lo]",
    f"{LOCALHOST}:",
    f"{LOCALHOST}:80",
    f"[::1]:{80}",
    "[::1]:",
    "[::1]x",
    "evil.example",
    f"{LOCALHOST}.evil.example",
    f"{LOCALHOST}@evil.example",
    "0.0.0.0",
    "[::]",
]


class _Passes:
    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b""})


async def _panel_status(
    host: str, extra: list[tuple[bytes, bytes]] | None = None
) -> int:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "root_path": "",
        "query_string": b"key=" + b"k" * 32,
        "headers": [(b"host", host.encode()), *(extra or [])],
    }
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b""}

    async def send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    panel = Protection(_Passes(), "k" * 32, limits=NotebookLimits())
    await panel(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    return int(start["status"])


async def test_the_panel_and_the_mcp_server_judge_a_host_header_alike(
    database: AsyncDatabase[Any],
) -> None:
    """Rule 2b: one reading of the Host header for both doors."""
    toolbox = Toolbox(
        DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            models={"s3_pebbles": Pebble},
        )
    )
    app = server_module.http_app(toolbox, host=LOCALHOST, allowed_hosts=())
    async with _serve(app) as port:
        for host in PARITY_HOSTS:
            panel = await _panel_status(host) != 421
            mcp = await _raw_status(port, [("host", host)]) != 421
            assert mcp is panel, f"{host!r}: panel {panel}, mcp {mcp}"


DUPLICATE_BINDS = [
    (LOCALHOST, (), LOCALHOST),
    (LOCALHOST, ("mcp.example.com",), "mcp.example.com"),
    ("0.0.0.0", (), LOCALHOST),  # a bind to every address
]


@pytest.mark.parametrize("bind, allowed, good", DUPLICATE_BINDS)
async def test_the_panel_and_the_mcp_server_refuse_duplicate_headers_alike(
    database: AsyncDatabase[Any],
    bind: str,
    allowed: tuple[str, ...],
    good: str,
) -> None:
    """On every bind, with or without `allowed_hosts`."""
    toolbox = Toolbox(
        DataService(
            database,
            Policy(mode=Mode.READ_ONLY),
            models={"s3_pebbles": Pebble},
        )
    )
    app = server_module.http_app(toolbox, host=bind, allowed_hosts=allowed)
    async with _serve(app) as port:
        evil = "evil.example"
        cases = [
            ([("host", good), ("host", evil)], [(b"host", evil.encode())]),
            ([("host", evil), ("host", good)], [(b"host", good.encode())]),
            (
                [
                    ("host", good),
                    ("origin", f"http://{evil}"),
                    ("origin", f"http://{good}"),
                ],
                [
                    (b"origin", f"http://{evil}".encode()),
                    (b"origin", f"http://{good}".encode()),
                ],
            ),
            (
                [
                    ("host", good),
                    ("origin", f"http://{good}"),
                    ("origin", f"http://{evil}"),
                ],
                [
                    (b"origin", f"http://{good}".encode()),
                    (b"origin", f"http://{evil}".encode()),
                ],
            ),
        ]
        for mcp_headers, panel_extra in cases:
            first_host = mcp_headers[0][1]
            panel = await _panel_status(first_host, panel_extra)
            mcp = await _raw_status(port, mcp_headers)
            assert panel == 400, (mcp_headers, panel)
            assert mcp == 400, (bind, allowed, mcp_headers, mcp)
