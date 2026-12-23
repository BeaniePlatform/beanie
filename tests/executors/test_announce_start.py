"""What the admin server says, and when (audit S6d-012): the address with the
key is announced once, only after the server listens, never for a start that
fails; a browser that cannot be opened does not stop the panel.

The import guard of `beanie/_announcing.py` (a missing uvicorn) and the
missing-extra check of `beanie mcp` run only in child processes
(`test_start_order.py`), which have no coverage."""

import asyncio
import os
import socket
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from beanie._announcing import AnnouncingServer
from beanie.executors._admin_server import announce_start
from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.servers import FREE_PORT, LOCALHOST, closed_port

pytestmark = pytest.mark.unit

PLAIN = f"http://{LOCALHOST}:{closed_port()}/"
ADDRESS = f"{PLAIN}?key=abc"


async def _app(scope: Any, receive: Any, send: Any) -> None:
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            else:
                await send({"type": "lifespan.shutdown.complete"})
                return


async def _failing_app(scope: Any, receive: Any, send: Any) -> None:
    if scope["type"] == "lifespan":
        await receive()
        await send({"type": "lifespan.startup.failed", "message": "no"})


def _config(port: int, app: Any = _app) -> uvicorn.Config:
    return uvicorn.Config(
        app, host=LOCALHOST, port=port, log_level="error", lifespan="on"
    )


def _listens(port: int) -> bool:
    try:
        with socket.create_connection((LOCALHOST, port), timeout=2.0):
            return True
    except OSError:
        return False


async def test_the_server_announces_itself_once_and_only_when_it_listens() -> (
    None
):
    port = closed_port()
    seen: list[bool] = []
    server = AnnouncingServer(
        _config(port), lambda: seen.append(_listens(port))
    )
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if seen or task.done():
            break
        await asyncio.sleep(0.05)
    server.should_exit = True
    await task
    assert seen == [True]


async def test_the_server_that_cannot_listen_announces_nothing() -> None:
    taken = socket.socket()
    taken.bind((LOCALHOST, FREE_PORT))
    taken.listen()
    port = taken.getsockname()[1]
    seen: list[str] = []
    try:
        server = AnnouncingServer(_config(port), lambda: seen.append("up"))
        with pytest.raises(SystemExit):
            await server.serve()
    finally:
        taken.close()
    assert seen == []


async def test_the_server_whose_application_does_not_start_announces_nothing() -> (
    None
):
    seen: list[str] = []
    server = AnnouncingServer(
        _config(closed_port(), _failing_app), lambda: seen.append("up")
    )
    with pytest.raises(SystemExit):
        await server.serve()
    assert seen == []


def test_the_local_panel_prints_its_address_with_the_key_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    announce_start(ADDRESS, server=False, opener=None)
    out = capsys.readouterr().out
    assert out.count(ADDRESS) == 1
    assert out.count("key=") == 1
    assert "Stop with Ctrl+C" in out


def test_the_server_mode_says_that_people_log_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    announce_start(PLAIN, server=True, opener=None)
    out = capsys.readouterr().out
    assert f"Beanie admin (server mode): {PLAIN}" in out
    assert "People log in with the users of the database." in out
    assert "key=" not in out


def test_the_browser_is_given_the_address_when_it_is_asked_for() -> None:
    opened: list[str] = []
    announce_start(ADDRESS, server=False, opener=opened.append)
    assert opened == [ADDRESS]


def test_the_browser_is_not_opened_without_the_option(
    capsys: pytest.CaptureFixture[str],
) -> None:
    announce_start(ADDRESS, server=False, opener=None)
    assert "browser" not in capsys.readouterr().err


def test_a_browser_that_cannot_be_opened_is_a_warning_not_a_failed_start(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(address: str) -> None:
        raise OSError("no display")

    announce_start(ADDRESS, server=False, opener=broken)
    captured = capsys.readouterr()
    assert ADDRESS in captured.out
    assert "The browser was not opened (no display)" in captured.err


def test_a_browser_error_of_the_webbrowser_module_is_a_warning_too(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(address: str) -> None:
        raise webbrowser.Error("could not locate runnable browser")

    announce_start(ADDRESS, server=False, opener=broken)
    captured = capsys.readouterr()
    assert ADDRESS in captured.out
    assert "could not locate runnable browser" in captured.err


def test_a_broken_stdout_stops_the_start_and_the_browser_is_not_opened(
    tmp_path: Path,
) -> None:
    """The child prints to a pipe that nobody reads: the error of the print is
    not the error of the browser, so it is not swallowed (and the browser is
    not opened)."""
    marker = tmp_path / "opened"
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from beanie.executors._admin_server import announce_start\n"
        "announce_start(sys.argv[1], server=False,\n"
        "    opener=lambda address: Path(sys.argv[2]).write_text(address))\n"
    )
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        done = subprocess.run(
            [sys.executable, "-c", code, ADDRESS, str(marker)],
            cwd=REPOSITORY,
            env={
                **environment_without_coverage(),
                "PYTHONPATH": str(REPOSITORY),
            },
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60.0,
            check=False,
        )
    finally:
        os.close(write_end)
    assert done.returncode != 0
    assert "BrokenPipeError" in done.stderr
    assert not marker.exists()


async def test_the_browser_is_opened_only_after_the_server_listens() -> None:
    port = closed_port()
    seen: list[bool] = []

    def opener(address: str) -> None:
        seen.append(_listens(port))

    server = AnnouncingServer(
        _config(port),
        lambda: announce_start(ADDRESS, server=False, opener=opener),
    )
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if seen or task.done():
            break
        await asyncio.sleep(0.05)
    server.should_exit = True
    await task
    assert seen == [True]
