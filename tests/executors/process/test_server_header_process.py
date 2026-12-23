"""The servers of `beanie admin` and `beanie mcp` do not name their software
(audit S6-013). A real process of each answers `/health` (open to everyone);
the answer must not carry a `server:` header such as `server: uvicorn`."""

import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pymongo.database import Database

from tests.support.database import server_dsn
from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.servers import LOCALHOST, closed_port

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

pytest.importorskip("mcp")
pytest.importorskip("uvicorn")


@contextmanager
def _running(
    tmp_path: Path, database: Database[Any], *command: str
) -> Iterator[str]:
    (tmp_path / "header_models.py").write_text(
        "from beanie import Document\n\n\nclass Note(Document):\n    n: int = 0\n",
        encoding="utf-8",
    )
    port = closed_port()
    env = environment_without_coverage()
    env["PYTHONPATH"] = f"{REPOSITORY}:{tmp_path}"
    log = (tmp_path / "server.log").open("w", encoding="utf-8")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "beanie.executors.cli",
            command[0],
            "--connection-string",
            server_dsn(),
            "--database",
            database.name,
            "--models",
            "header_models",
            *command[1:],
            "--host",
            LOCALHOST,
            "--port",
            str(port),
        ],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=log,
    )
    base = f"http://{LOCALHOST}:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            assert process.poll() is None, (tmp_path / "server.log").read_text(
                encoding="utf-8"
            )
            try:
                if httpx2.get(f"{base}/health", timeout=1).status_code == 200:
                    break
            except httpx2.TransportError:
                pass
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.2)
        yield base
    finally:
        process.terminate()
        process.wait(timeout=20)
        log.close()


@pytest.mark.parametrize(
    "command",
    [
        ("admin",),
        ("mcp", "--run", "local", "--transport", "http"),
    ],
    ids=["admin", "mcp-http"],
)
def test_a_server_does_not_name_its_software(
    tmp_path: Path, sync_database: Database[Any], command: tuple[str, ...]
) -> None:
    with _running(tmp_path, sync_database, *command) as base:
        answer = httpx2.get(f"{base}/health", timeout=5)
    assert answer.status_code == 200
    assert "server" not in answer.headers, (
        f"the answer names its software: server: {answer.headers['server']}"
    )
