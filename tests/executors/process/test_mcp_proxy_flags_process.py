"""`beanie mcp --run server` as a real process: the proxy flags reach uvicorn.
Behind a trusted proxy every client has its own address from
`X-Forwarded-For`, so a flood of made-up tokens (that start alike) from one client does not use
up the limit of the others; without the flags every request has the address
of the proxy and the same flood is refused with 429."""

import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from click.testing import CliRunner
from pymongo.database import Database

from beanie.executors.cli import cli
from tests.support.database import server_dsn
from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.servers import LOCALHOST, closed_port

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")

REQUESTS = 40  # more than the 30 lookups one source may make in 10 seconds


@contextmanager
def _server(
    tmp_path: Path, database: Database[Any], *flags: str
) -> Iterator[str]:
    (tmp_path / "proxy_models.py").write_text(
        "from beanie import Document\n\n\nclass Note(Document):\n    n: int = 0\n",
        encoding="utf-8",
    )
    common = ["--connection-string", server_dsn(), "--database", database.name]
    made = CliRunner().invoke(
        cli, ["mcp", *common, "user", "create", "ann", "--role", "admin"]
    )
    assert made.exit_code == 0, made.output
    port = closed_port()
    env = environment_without_coverage()
    env["PYTHONPATH"] = f"{REPOSITORY}:{tmp_path}"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "beanie.executors.cli",
            "mcp",
            *common,
            "--models",
            "proxy_models",
            "--run",
            "server",
            "--transport",
            "http",
            "--host",
            LOCALHOST,
            "--port",
            str(port),
            *flags,
        ],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    base = f"http://{LOCALHOST}:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            assert process.poll() is None, (
                process.stderr and process.stderr.read()
            )
            try:
                if httpx2.get(f"{base}/health", timeout=1).status_code == 200:
                    break
            except httpx2.TransportError:
                pass
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.2)
        yield f"{base}/mcp"
    finally:
        process.terminate()
        process.wait(timeout=20)
        if process.stderr is not None:
            process.stderr.close()


def _refused(url: str) -> int:
    """How many of a flood of made-up tokens, each said to come from another
    client, the server refuses with 429."""
    refused = 0
    with httpx2.Client(timeout=10) as client:
        for number in range(REQUESTS):
            answer = client.post(
                url,
                headers={
                    "Authorization": f"Bearer bmcp_abcdefg{number}",
                    "X-Forwarded-For": f"10.1.{number // 250}.{number % 250}",
                },
                json={},
            )
            refused += answer.status_code == 429
    return refused


def test_a_trusted_proxy_gives_every_client_its_own_address(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    with _server(
        tmp_path,
        sync_database,
        "--proxy-headers",
        "--forwarded-allow-ips",
        LOCALHOST,
    ) as url:
        assert _refused(url) == 0


def test_without_the_proxy_flags_every_client_has_the_proxy_address(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    with _server(tmp_path, sync_database, "--no-proxy-headers") as url:
        assert _refused(url) > 0


def test_the_proxy_headers_are_off_by_default(
    tmp_path: Path, sync_database: Database[Any]
) -> None:
    with _server(tmp_path, sync_database) as url:
        assert _refused(url) > 0
