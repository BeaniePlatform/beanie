"""tests/support/servers.py: a small real HTTP server on a free port and a
port with nothing behind it."""

import asyncio
import json
from urllib.parse import urlsplit

import pytest

from tests.support.servers import (
    Request,
    closed_port,
    closed_url,
    http_server,
)

pytestmark = pytest.mark.unit


async def raw_request(url: str, request: bytes) -> bytes:
    host, _, port = url.removeprefix("http://").partition(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(request)
    await writer.drain()
    answer = await reader.read()
    writer.close()
    await writer.wait_closed()
    return answer


async def test_the_server_answers_with_the_status_and_json_of_the_handler():
    seen: list[Request] = []

    def handler(request: Request) -> tuple[int, object]:
        seen.append(request)
        return 201, {"path": request.path}

    async with http_server(handler) as url:
        answer = await raw_request(
            url,
            b"POST /things?x=1 HTTP/1.1\r\nHost: t\r\nContent-Length: 4\r\n\r\nbody",
        )
    head, _, body = answer.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 201")
    assert json.loads(body) == {"path": "/things?x=1"}
    assert [(r.method, r.path, r.body) for r in seen] == [
        ("POST", "/things?x=1", b"body")
    ]
    assert seen[0].headers["host"] == "t"


async def test_every_server_gets_its_own_free_port():
    def handler(request: Request) -> tuple[int, object]:
        return 200, {}

    async with http_server(handler) as first, http_server(handler) as second:
        assert first != second
        assert urlsplit(first).port


async def test_the_server_is_gone_after_the_block():
    def handler(request: Request) -> tuple[int, object]:
        return 200, {}

    async with http_server(handler) as url:
        port = int(url.rsplit(":", 1)[1])
    with pytest.raises(ConnectionRefusedError):
        await asyncio.open_connection("127.0.0.1", port)


async def test_nothing_listens_on_a_closed_port():
    port = closed_port()
    with pytest.raises(ConnectionRefusedError):
        await asyncio.open_connection("127.0.0.1", port)


async def test_a_closed_url_names_a_port_with_nothing_on_it():
    url = urlsplit(closed_url())
    assert url.hostname
    assert url.port
    with pytest.raises(ConnectionRefusedError):
        await asyncio.open_connection(url.hostname, url.port)


def test_a_closed_url_has_the_scheme_that_was_asked_for():
    url = urlsplit(closed_url("redis"))
    assert url.scheme == "redis"
    assert url.hostname
    assert url.port
    assert urlsplit(closed_url()).scheme == "http"
