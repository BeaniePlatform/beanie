"""Unit tests for loopback host checks (`beanie._net.is_loopback`) across panel,
notebook gateway, MCP server, and local panel Host-header guard."""

from __future__ import annotations

import asyncio
from typing import Any

import click
import pytest

from beanie import _net
from beanie.exceptions import AdminSettingsError, McpSettingsError
from beanie.executors import _admin_server as admin
from beanie.executors._config import META_KEY
from beanie.notebook._limits import NotebookLimits
from beanie.platform.access import RunMode
from beanie.platform.admin._notebook_container import parse_gateway
from beanie.platform.admin._security import Protection
from beanie.platform.mcp._runtime import resolve_run
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.unit

KEY = "k" * 32


@pytest.mark.parametrize(
    "host, local",
    [
        (LOCALHOST, True),
        ("127.5.5.5", True),
        ("::1", True),
        ("localhost", True),
        ("LOCALHOST", True),
        (f"::ffff:{LOCALHOST}", True),
        ("0.0.0.0", False),
        ("::", False),
        ("10.0.0.5", False),
        ("::ffff:10.0.0.5", False),
        ("localhost.example.test", False),
        ("panel.example", False),
        ("", False),
        (None, False),
    ],
)
def test_the_host_is_read_as_an_address_not_as_a_text(
    host: str | None, local: bool
) -> None:
    assert _net.is_loopback(host) is local


def _settings_check(host: str) -> None:
    ctx = click.Context(admin.admin_command)
    ctx.meta[META_KEY] = {}
    settings = admin.AdminSettings.from_context(ctx)
    settings.check(ctx, server=False, host=host)


@pytest.mark.parametrize("host", ["127.0.0.2", f"::ffff:{LOCALHOST}"])
def test_the_local_panel_accepts_every_loopback_address(host: str) -> None:
    _settings_check(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "10.0.0.5"])
def test_the_local_panel_refuses_a_host_that_is_not_this_machine(
    host: str,
) -> None:
    with pytest.raises(click.ClickException, match="loopback only"):
        _settings_check(host)


def test_the_notebook_gateway_accepts_every_loopback_address() -> None:
    port = closed_port()
    assert parse_gateway(f"127.0.0.2:{port}") == ("127.0.0.2", port, None)
    assert parse_gateway(f"[::1]:{port}") == ("::1", port, None)


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.5", ""])
def test_the_notebook_gateway_refuses_a_host_that_is_not_this_machine(
    host: str,
) -> None:
    port = closed_port()
    with pytest.raises(AdminSettingsError, match="a port on this machine"):
        parse_gateway(f"{host}:{port}")


@pytest.mark.parametrize("host", ["127.0.0.2", f"::ffff:{LOCALHOST}", "::1"])
def test_the_local_mcp_server_accepts_every_loopback_address(
    host: str,
) -> None:
    assert resolve_run(RunMode.LOCAL, "http", host) is RunMode.LOCAL


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.5", "mcp.example"])
def test_the_local_mcp_server_refuses_a_host_that_is_not_this_machine(
    host: str,
) -> None:
    with pytest.raises(McpSettingsError, match="local mode on"):
        resolve_run(RunMode.LOCAL, "http", host)


class _Inner:
    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"ok"})


async def _status_for(guard: Any, host: str) -> int:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "root_path": "",
        "query_string": f"key={KEY}".encode(),
        "headers": [(b"host", host.encode())],
    }
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b""}

    async def send(message: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        sent.append(message)

    await guard(scope, receive, send)
    return int(
        next(m for m in sent if m["type"] == "http.response.start")["status"]
    )


def _local_panel(**given: Any) -> Protection:
    return Protection(_Inner(), KEY, limits=NotebookLimits(), **given)


@pytest.mark.parametrize(
    "host_part, with_port",
    [
        (LOCALHOST, False),
        (LOCALHOST, True),
        ("127.0.0.2", True),
        ("localhost", False),
        ("LOCALHOST", True),
        ("[::1]", False),
        ("[::1]", True),
        (f"[::ffff:{LOCALHOST}]", True),
    ],
)
async def test_the_host_header_of_this_machine_is_answered(
    host_part: str, with_port: bool
) -> None:
    header = f"{host_part}:{closed_port()}" if with_port else host_part
    assert await _status_for(_local_panel(), header) == 303


@pytest.mark.parametrize(
    "host",
    [
        "",
        "evil.example",
        f"{LOCALHOST}.evil.example",
        "localhost.evil.example",
        f"{LOCALHOST}@evil.example",
        f"http://{LOCALHOST}@evil.example",
        "[::1]@evil.example",
        f"{LOCALHOST}/evil",
        f"{LOCALHOST} evil",
        "[::1",
    ],
)
async def test_a_host_header_of_another_machine_is_refused(host: str) -> None:
    assert await _status_for(_local_panel(), host) == 421


@pytest.mark.parametrize("host_part", ["0.0.0.0", "[::]"])
async def test_a_wildcard_host_header_with_port_is_refused(
    host_part: str,
) -> None:
    assert (
        await _status_for(_local_panel(), f"{host_part}:{closed_port()}")
        == 421
    )


async def test_a_list_of_names_replaces_the_loopback_rule() -> None:
    port = closed_port()
    panel = _local_panel(allowed_hosts=("panel.example",))
    assert await _status_for(panel, f"panel.example:{port}") == 303
    assert await _status_for(panel, f"{LOCALHOST}:{port}") == 421
