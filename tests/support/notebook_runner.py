"""Reusable helpers for beanie.platform.admin notebook tests (helpers only, never models)."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import queue
import socket
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import uvicorn
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import InvalidOperation, PyMongoError

from beanie.notebook._container.http import build_app
from beanie.notebook._container.runner import Runner
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol, worker
from beanie.platform.admin._notebooks import (
    NotebookProcess,
    Notebooks,
    ProcessLike,
)
from beanie.platform.introspection._description import describe_models
from beanie.platform.introspection._import import import_documents
from tests.support.database import dsn_with_database
from tests.support.servers import LOCALHOST, closed_port


class FakeChannel:
    """In-process channel matching `beanie.platform.admin._notebook_runner.Channel`."""

    def __init__(self) -> None:
        self._lines: queue.Queue[str | None] = queue.Queue()
        self.sent: list[dict[str, Any]] = []
        self.reader = iter(self._lines.get, None)

    def feed(self, message: str | dict[str, Any]) -> None:
        text = message if isinstance(message, str) else json.dumps(message)
        self._lines.put(text + "\n")

    def close(self) -> None:
        self._lines.put(None)

    def send(self, message: dict[str, Any]) -> None:
        self.sent.append(message)


class RecordingJournal:
    """In-memory journal recording `begin` entries for notebook tests."""

    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    async def begin(self, **entry: Any) -> int:
        await asyncio.sleep(0)
        self.entries.append(entry)
        return len(self.entries)

    async def finish(self, entry: int, **kw: Any) -> None:
        await asyncio.sleep(0)


class RecordingRunnerClient:
    """In-memory runner client recording `start` kwargs for notebook tests."""

    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start(
        self, owner: str, notebook: str, **kw: Any
    ) -> dict[str, str]:
        self.started.append(kw)
        return {"session": "s1"}

    async def reset(self, epoch: str, panel: str | None = None) -> None:
        await asyncio.sleep(0)


@asynccontextmanager
async def serve_runner_http(runner: Runner, token: str) -> AsyncIterator[str]:
    """Run a real local HTTP server for a notebook Runner on a free loopback port."""
    port = closed_port()
    app = build_app(runner, token)
    config = uvicorn.Config(
        app, host=LOCALHOST, port=port, log_level="warning", lifespan="off"
    )
    server = uvicorn.Server(config)
    task = asyncio.get_running_loop().create_task(server.serve())
    for _ in range(200):
        if server.started or task.done():
            break
        await asyncio.sleep(0.02)
    if not server.started:
        task.cancel()
        raise RuntimeError(
            f"test runner server failed to bind {LOCALHOST}:{port}"
        )
    try:
        yield f"http://{LOCALHOST}:{port}"
    finally:
        server.should_exit = True
        await task


def _is_mongo_client(candidate: object) -> bool:
    try:
        return isinstance(candidate, AsyncMongoClient)
    except ReferenceError:
        return False


def open_mongo_clients() -> dict[int, AsyncMongoClient[Any]]:
    """Snapshot all live AsyncMongoClient instances in memory."""
    return {id(obj): obj for obj in gc.get_objects() if _is_mongo_client(obj)}


async def is_client_closed(client: AsyncMongoClient[Any]) -> bool:
    """Return True when `client` has been closed."""
    try:
        await client.admin.command("ping")
    except InvalidOperation:
        return True
    except PyMongoError:
        return False
    return False


def write_importable_module(
    tmp_path: Path, module_name: str, source: str
) -> Path:
    """Write a Python module under `tmp_path` so subprocesses or `load_models` can import it."""
    path = tmp_path / f"{module_name}.py"
    path.write_text(source, encoding="utf-8")
    return path


def with_sys_path(tmp_path: Path) -> list[str]:
    """Ensure `tmp_path` is at the front of `sys.path` and return a cleanup list."""
    entry = str(tmp_path)
    if entry not in sys.path:
        sys.path.insert(0, entry)
        return [entry]
    return []


def remove_sys_path(added: list[str], module_names: list[str]) -> None:
    """Undo `with_sys_path` and purge temporary modules from `sys.modules`."""
    for name in module_names:
        sys.modules.pop(name, None)
    for entry in added:
        if entry in sys.path:
            sys.path.remove(entry)


async def fine_login(uri: str) -> str | None:
    """Explicit login check callback for unauthenticated local test MongoDB."""
    await asyncio.sleep(0)
    return None


class LocalNotebooks(Notebooks):
    """Notebooks subclass passing an explicit `login_check` for unauthenticated test MongoDB."""

    def __init__(
        self,
        *args: Any,
        login_check: Callable[[str], Awaitable[str | None]] = fine_login,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._login_check = login_check

    def _new_process(self, owner: str) -> ProcessLike:
        return NotebookProcess(
            self._dsn,
            self._database,
            self._modules,
            limits=self._limits,
            login_check=self._login_check,
        )


def use_local_notebooks(
    app: Any,
    login_check: Callable[[str], Awaitable[str | None]] = fine_login,
) -> LocalNotebooks:
    """Replace an app's local `Notebooks` manager with a `LocalNotebooks` using `login_check`."""
    current = app.state.admin.notebooks
    assert isinstance(current, Notebooks)
    replacement = LocalNotebooks(
        current._dsn,
        current._database,
        current._modules,
        timeout=current._timeout,
        idle=current._idle,
        limits=current._limits,
        store=current._store,
        policy=current._policy,
        retention_days=current._retention,
        clock=current._clock,
        login_check=login_check,
    )
    app.state.admin.notebooks = replacement
    return replacement


@contextmanager
def local_module(
    tmp_path: Path, module_name: str, source: str
) -> Iterator[str]:
    """Write a temporary module under `tmp_path`, add it to `sys.path`, and clean up."""
    write_importable_module(tmp_path, module_name, source)
    added = with_sys_path(tmp_path)
    try:
        yield module_name
    finally:
        remove_sys_path(added, [module_name])


def describe_module(module_name: str) -> str:
    """Import Beanie documents from `module_name` and return their JSON description."""
    found = import_documents([module_name], "BEANIE_NOTEBOOK_MODELS")
    return json.dumps(describe_models(list(found.values())).data)


async def run_worker_cell(
    parent: socket.socket,
    reader: Any,
    req_id: int,
    cell_id: str,
    code: str,
) -> protocol.Message:
    """Send a `cell.run` request to a container worker socket and return its `cell.done` message."""
    parent.sendall(
        protocol.encode(
            protocol.request(
                req_id,
                protocol.Method.CELL_RUN,
                {"id": cell_id, "code": code},
            )
        )
    )
    while True:
        msg = protocol.decode(await asyncio.to_thread(reader.readline))
        if msg.method == protocol.Method.CELL_DONE:
            return msg


@asynccontextmanager
async def container_worker(
    tmp_path: Path,
    module_name: str,
    source: str,
    notebook_db: AsyncDatabase[Any],
    rights: RightsProfile,
) -> AsyncIterator[tuple[socket.socket, Any]]:
    """Start a real `worker.serve` over socketpair with rights, models, and DB login."""
    write_importable_module(tmp_path, module_name, source)
    added = with_sys_path(tmp_path)
    parent, child = socket.socketpair()
    parent.settimeout(10.0)
    task = asyncio.create_task(worker.serve(child))
    reader = parent.makefile("rb")
    try:
        models_json = describe_module(module_name)
        ready = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ready.method == protocol.Method.READY

        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_RIGHTS,
                    {"rights": rights.model_dump_json()},
                )
            )
        )
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_MODELS, {"models": models_json}
                )
            )
        )
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_LOGIN,
                    {"uri": dsn_with_database(notebook_db.name)},
                )
            )
        )
        yield parent, reader
    finally:
        reader.close()
        parent.close()
        child.close()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        remove_sys_path(added, [module_name])


def find_table(outputs: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the first table output item from a cell's outputs list."""
    tables = [item for item in outputs if item.get("type") == "table"]
    assert tables, f"expected table output, got: {outputs!r}"
    return tables[0]


def cell_by_column(
    table: dict[str, Any], row_idx: int, col_name: str
) -> dict[str, Any]:
    """Return the cell dict at `(row_idx, col_name)` in a notebook table output."""
    idx = table["columns"].index(col_name)
    return table["rows"][row_idx][idx]


def auth_dsn(db_name: str, credentials: str = "reader:secret") -> str:
    """Return a MongoDB DSN for `db_name` with embedded `credentials`."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(dsn_with_database(db_name))
    return urlunsplit(parts._replace(netloc=f"{credentials}@{parts.netloc}"))


class RelayStub:
    """In-memory relay stub for container-mode notebook tests."""

    async def open(
        self, session_id: str, person: str, *, uid: int | None = None
    ) -> str:
        await asyncio.sleep(0)
        return f"/run/beanie/relay/{session_id}.sock"

    async def close(self, session_id: str) -> None:
        await asyncio.sleep(0)

    async def close_all(self) -> None:
        await asyncio.sleep(0)
