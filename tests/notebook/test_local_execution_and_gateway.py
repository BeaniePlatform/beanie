"""Feature tests for notebook gateway binding, journal lifecycle, local process limits, and run correlation."""

from __future__ import annotations

import asyncio
import contextlib
import json
import signal
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from pymongo.asynchronous.database import AsyncDatabase
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse
from starlette.routing import Route

from beanie.exceptions import (
    AccessError,
    AdminSettingsError,
    ChartError,
    ContainerError,
    NotebookError,
)
from beanie.notebook._kernel.chart import Chart
from beanie.notebook._limits import LIMITS
from beanie.platform.access import RunMode
from beanie.platform.access._journal import Journal, journal_collection
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._notebook_container import (
    ContainerProcess,
    NotebookGateway,
    _wait_gateway_started,
    parse_gateway,
    serve_gateway,
)
from beanie.platform.admin._notebook_pages import NotebookPages
from beanie.platform.admin._notebook_runner import _serve_cells
from beanie.platform.admin._notebook_sessions import ContainerSessionStore
from beanie.platform.admin._notebooks import (
    Notebook,
    NotebookProcess,
    Notebooks,
    Result,
)
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, open_admin_client
from tests.support.database import (
    dsn_with_database,
    scratch_database,
    server_dsn,
)
from tests.support.notebook_runner import (
    LocalNotebooks,
    fine_login,
    use_local_notebooks,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

CSRF_HEADERS = {"X-CSRF-Token": csrf_token(KEY)}
GATEWAY_TOKEN = "g" * 40


@pytest.fixture(autouse=True)
def _isolated_notebook_home(tmp_path: Path, monkeypatch: Any) -> None:
    """Keep local panel notebook files inside tmp_path."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


@pytest.fixture
async def scratch_db() -> AsyncIterator[AsyncDatabase[Any]]:
    """A unique throwaway database on the test MongoDB server."""
    async with scratch_database("nb_local") as db:
        yield db


@pytest.fixture
async def local_books(
    scratch_db: AsyncDatabase[Any],
) -> AsyncIterator[LocalNotebooks]:
    """Local notebook manager backed by a real subprocess and scratch DB."""
    books = LocalNotebooks(server_dsn(), scratch_db.name, [], timeout=15.0)
    try:
        yield books
    finally:
        await books.close()


# -- gateway port validation, busy port, and signal preservation ---------------


def test_parse_gateway_rejects_out_of_range_ports() -> None:
    assert parse_gateway(f"{LOCALHOST}:1") == (LOCALHOST, 1, None)
    assert parse_gateway(f"{LOCALHOST}:65535") == (LOCALHOST, 65535, None)
    for bad in (
        f"{LOCALHOST}:0",
        f"{LOCALHOST}:65536",
        f"{LOCALHOST}:99999",
    ):
        with pytest.raises(AdminSettingsError) as raised:
            parse_gateway(bad)
        assert "port" in str(raised.value).lower()
        assert raised.value.beanie_hint


async def test_serve_gateway_on_busy_port_raises_admin_settings_error_without_exiting() -> (
    None
):
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind((LOCALHOST, 0))
    holder.listen(1)
    busy_port = holder.getsockname()[1]
    try:
        with pytest.raises(AdminSettingsError) as raised:
            await serve_gateway(Starlette(), f"{LOCALHOST}:{busy_port}")
        assert str(busy_port) in str(raised.value)
        assert raised.value.beanie_hint
    finally:
        holder.close()


async def test_serve_gateway_preserves_process_signal_handlers() -> None:
    async def ping(_request: Request) -> PlainTextResponse:
        await asyncio.sleep(0)
        return PlainTextResponse("pong")

    app = Starlette(routes=[Route("/ping", ping)])
    before_int = signal.getsignal(signal.SIGINT)
    before_term = signal.getsignal(signal.SIGTERM)
    port = closed_port()
    stop = await serve_gateway(app, f"{LOCALHOST}:{port}")
    try:
        assert signal.getsignal(signal.SIGINT) is before_int
        assert signal.getsignal(signal.SIGTERM) is before_term
        async with httpx2.AsyncClient() as http:
            reply = await http.get(f"http://{LOCALHOST}:{port}/ping")
        assert reply.status_code == 200
        assert reply.text == "pong"
        assert signal.getsignal(signal.SIGINT) is before_int
        assert signal.getsignal(signal.SIGTERM) is before_term
    finally:
        await stop()
    assert signal.getsignal(signal.SIGINT) is before_int
    assert signal.getsignal(signal.SIGTERM) is before_term


async def test_serve_gateway_over_unix_socket_in_private_dir(
    tmp_path: Path,
) -> None:
    private = tmp_path / "private_sock"
    private.mkdir(mode=0o700)
    sock_path = private / "gateway.sock"
    stop = await serve_gateway(Starlette(), f"unix:{sock_path}")
    try:
        assert sock_path.exists()
    finally:
        await stop()


async def test_wait_gateway_started_closes_socket_and_raises_with_cause_on_failure() -> (
    None
):
    server = SimpleNamespace(started=False)

    async def fail() -> None:
        await asyncio.sleep(0)
        raise RuntimeError("uvicorn startup crashed")

    sock_fail = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    task_fail = asyncio.create_task(fail())
    with pytest.raises(AdminSettingsError) as raised_fail:
        await _wait_gateway_started(
            server, task_fail, sock_fail, f"{LOCALHOST}:{closed_port()}"
        )
    assert isinstance(raised_fail.value.__cause__, RuntimeError)
    assert raised_fail.value.beanie_hint
    assert sock_fail.fileno() == -1

    async def stall() -> None:
        await asyncio.sleep(10)

    sock_cancel = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    task_cancel = asyncio.create_task(stall())
    task_cancel.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task_cancel
    with pytest.raises(AdminSettingsError) as raised_cancel:
        await _wait_gateway_started(
            server, task_cancel, sock_cancel, f"{LOCALHOST}:{closed_port()}"
        )
    assert raised_cancel.value.__cause__ is None
    assert raised_cancel.value.beanie_hint
    assert sock_cancel.fileno() == -1


# -- cell run journal lifecycle (busy refusal and unexpected errors) -----------


async def test_busy_cell_run_returns_409_without_leaving_pending_journal_entry(
    scratch_db: AsyncDatabase[Any], tmp_path: Path
) -> None:
    config = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=dsn_with_database(scratch_db.name),
    )
    running_flag = tmp_path / "cell_running.flag"
    async with open_admin_client(scratch_db, config=config) as client:
        use_local_notebooks(client.app)
        created = await client.post("/notebook", headers=CSRF_HEADERS)
        assert created.status_code == 303
        notebook_id = created.headers["location"].rstrip("/").split("/")[-1]
        page = await client.get(f"/notebook/{notebook_id}")
        first_cell = page.text.split("/cells/")[1].split("/")[0]
        run_url = f"/notebook/{notebook_id}/cells/{first_cell}/run"
        slow = asyncio.create_task(
            client.post(
                run_url,
                data={
                    "code": (
                        "import asyncio\n"
                        "from pathlib import Path\n"
                        f"Path({str(running_flag)!r}).write_text('1')\n"
                        "await asyncio.sleep(5)"
                    )
                },
                headers=CSRF_HEADERS,
            )
        )
        try:
            for _ in range(200):
                if running_flag.exists():
                    break
                await asyncio.sleep(0.05)
            assert running_flag.exists()
            check = await client.get(f"/notebook/{notebook_id}")
            assert "kernel busy" in check.text
            busy = await client.post(
                run_url, data={"code": "1 + 1"}, headers=CSRF_HEADERS
            )
            assert busy.status_code == 409
            assert "running" in busy.text.lower()
        finally:
            await client.post(
                f"/notebook/{notebook_id}/stop", headers=CSRF_HEADERS
            )
            await slow

        journal = client.app.state.admin.journal
        assert journal is not None
        entries = [
            doc
            for doc in journal._rows.values()
            if not doc.security and doc.action == "notebook.run"
        ]
    assert len(entries) == 1
    assert entries[0].status == "failed"
    assert entries[0].error == "stopped"


async def test_unexpected_error_during_cell_run_finishes_journal_entry_as_failed(
    scratch_db: AsyncDatabase[Any],
) -> None:
    class FailingProcess:
        models: list[str] = []
        reads_known = False

        @property
        def alive(self) -> bool:
            return True

        async def start(self) -> None:
            return None

        async def run(self, cell_id: str, code: str, timeout: float) -> Result:
            raise RuntimeError("unexpected kernel failure")

        async def send(self, message: dict[str, Any]) -> None:
            return None

        async def kill(self) -> None:
            return None

    journal = Journal(scratch_db)
    books = Notebooks(server_dsn(), scratch_db.name, [])
    book = Notebook(None, "Crash Test", FailingProcess(), 10.0, LIMITS)
    books._books[book.id] = book
    cell_id = book.cells[0].id

    class PolicyAllowAll:
        def rights_of(self, name: str) -> set[Any]:
            return set()

    async def ensure(_request: Request) -> Any:
        await asyncio.sleep(0)
        return scratch_db

    state = SimpleNamespace(
        notebooks=books,
        notebook_mode=NotebookMode.LOCAL,
        notebook_off=None,
        notebook_limits=LIMITS,
        journal=journal,
        ensure=ensure,
        _policy=lambda _principal: PolicyAllowAll(),
    )

    async def render(
        _request: Request, _template: str, **kw: Any
    ) -> HTMLResponse:
        await asyncio.sleep(0)
        return HTMLResponse("", status_code=kw.get("status", 200))

    pages = NotebookPages(state, render, RunMode.LOCAL)
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": f"/notebook/{book.id}/cells/{cell_id}/run",
        "headers": [],
        "query_string": b"",
        "root_path": "",
    }
    request = Request(scope)

    with pytest.raises(RuntimeError, match="unexpected kernel failure"):
        await pages.run_cell(request, book.id, cell_id, code="1 + 1")

    entries = [
        doc
        async for doc in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False, "action": "notebook.run"}
        )
    ]
    assert len(entries) == 1
    assert entries[0]["status"] == "failed"
    assert entries[0]["error"] == "RuntimeError"


async def test_run_cell_race_busy_finishes_journal_and_handles_access_and_save_errors(
    scratch_db: AsyncDatabase[Any],
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowOrAccessProcess:
        models: list[str] = []
        reads_known = False

        def __init__(self, *, raise_access: bool = False) -> None:
            self._raise_access = raise_access

        @property
        def alive(self) -> bool:
            return True

        async def start(self) -> None:
            return None

        async def run(self, cell_id: str, code: str, timeout: float) -> Result:
            if self._raise_access:
                raise AccessError("collection forbidden", hint="Ask admin.")
            started.set()
            await release.wait()
            return Result("ok")

        async def send(self, message: dict[str, Any]) -> None:
            return None

        async def kill(self) -> None:
            return None

    class PolicyAllowAll:
        def rights_of(self, name: str) -> set[Any]:
            return set()

    async def ensure(_request: Request) -> Any:
        await asyncio.sleep(0)
        return scratch_db

    async def render(
        _request: Request, _template: str, **kw: Any
    ) -> HTMLResponse:
        await asyncio.sleep(0)
        return HTMLResponse("", status_code=kw.get("status", 200))

    # 1) Race NotebookBusyError after journal.begin (covers started_here=False + 409 finish)
    books_race = Notebooks(server_dsn(), scratch_db.name, [])
    book_race = Notebook(None, "Race", SlowOrAccessProcess(), 10.0, LIMITS)
    books_race._books[book_race.id] = book_race
    cell_race = book_race.cells[0].id
    bg_holder: list[asyncio.Task[Any]] = []

    class RacingJournal(Journal):
        async def begin(self, **kw: Any) -> Any:
            opened = await super().begin(**kw)
            bg_holder.append(asyncio.create_task(book_race.run(cell_race)))
            await asyncio.wait_for(started.wait(), 5.0)
            return opened

    state_race = SimpleNamespace(
        notebooks=books_race,
        notebook_mode=NotebookMode.LOCAL,
        notebook_off=None,
        notebook_limits=LIMITS,
        journal=RacingJournal(scratch_db),
        ensure=ensure,
        _policy=lambda _principal: PolicyAllowAll(),
    )
    pages_race = NotebookPages(state_race, render, RunMode.LOCAL)
    req_race = Request(
        {
            "type": "http",
            "method": "POST",
            "path": f"/notebook/{book_race.id}/cells/{cell_race}/run",
            "headers": [],
            "query_string": b"",
            "root_path": "",
        }
    )
    try:
        reply = await pages_race.run_cell(
            req_race, book_race.id, cell_race, code="1"
        )
        assert reply.status_code == 409
    finally:
        release.set()
        if bg_holder:
            await bg_holder[0]

    race_entries = [
        doc
        async for doc in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False, "action": "notebook.run"}
        )
    ]
    assert len(race_entries) == 1
    assert race_entries[0]["status"] == "failed"
    assert race_entries[0]["error"] == "NotebookBusyError"

    # 2) AccessError from book.run + NotebookError on post-run books.save
    class FailSecondSaveStore:
        def __init__(self) -> None:
            self.calls = 0

        def with_limits(self, _limits: Any) -> Any:
            return self

        async def list_of(self, _owner: str | None) -> list[Any]:
            await asyncio.sleep(0)
            return []

        async def save(
            self,
            owner: str | None,
            notebook_id: str,
            title: str,
            ipynb: dict[str, Any],
            *,
            revision: int | None = None,
        ) -> Any:
            await asyncio.sleep(0)
            self.calls += 1
            if self.calls >= 2:
                raise NotebookError(
                    "disk full", "notebook_write", hint="Free disk space."
                )
            return SimpleNamespace(revision=(revision or 0) + 1)

    store_stub: Any = FailSecondSaveStore()
    books_err = Notebooks(
        server_dsn(),
        scratch_db.name,
        [],
        store=store_stub,
    )
    book_err = Notebook(
        None, "AccessErr", SlowOrAccessProcess(raise_access=True), 10.0, LIMITS
    )
    books_err._books[book_err.id] = book_err
    cell_err = book_err.cells[0]
    state_err = SimpleNamespace(
        notebooks=books_err,
        notebook_mode=NotebookMode.LOCAL,
        notebook_off=None,
        notebook_limits=LIMITS,
        journal=Journal(scratch_db),
        ensure=ensure,
        _policy=lambda _principal: PolicyAllowAll(),
    )
    pages_err = NotebookPages(state_err, render, RunMode.LOCAL)
    req_err = Request(
        {
            "type": "http",
            "method": "POST",
            "path": f"/notebook/{book_err.id}/cells/{cell_err.id}/run",
            "headers": [],
            "query_string": b"",
            "root_path": "",
        }
    )
    res_err = await pages_err.run_cell(
        req_err, book_err.id, cell_err.id, code="1"
    )
    assert res_err.status_code == 200
    assert cell_err.status == "error"
    assert cell_err.note is not None
    assert "collection forbidden" in cell_err.note
    assert cell_err.unsaved is not None
    assert "disk full" in cell_err.unsaved


# -- container start journal and gateway stop events ---------------------------


async def test_container_start_failure_marks_journal_entry_failed_not_ok(
    scratch_db: AsyncDatabase[Any],
) -> None:
    class FailingRunnerClient:
        async def start(
            self, owner: str, notebook: str, **kw: Any
        ) -> dict[str, Any]:
            raise ContainerError(
                "image pull failed", hint="Check the runner image."
            )

    state = SimpleNamespace(journal=Journal(scratch_db))
    gateway = NotebookGateway(
        state,
        GATEWAY_TOKEN,
        sessions=ContainerSessionStore(lambda: scratch_db, "_beanie_admin"),
    )
    process = ContainerProcess("ana", FailingRunnerClient(), gateway)
    process.notebook_id = "nb-fail"

    with pytest.raises(ContainerError, match="image pull failed"):
        await process.start()

    entries = [
        doc
        async for doc in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False, "action": "notebook.start"}
        )
    ]
    assert len(entries) == 1
    assert entries[0]["status"] == "failed"
    assert entries[0]["error"] == "ContainerError"


async def test_container_stop_during_start_marks_journal_entry_failed_not_ok(
    scratch_db: AsyncDatabase[Any],
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    stopped: list[tuple[str, str]] = []

    class SlowStartClient:
        async def start(
            self, owner: str, notebook: str, **kw: Any
        ) -> dict[str, str]:
            started.set()
            await release.wait()
            return {"session": "sess-slow"}

        async def stop(
            self, session: str, owner: str, reason: str = "stop"
        ) -> None:
            stopped.append((session, reason))

    state = SimpleNamespace(journal=Journal(scratch_db))
    gateway = NotebookGateway(
        state,
        GATEWAY_TOKEN,
        sessions=ContainerSessionStore(lambda: scratch_db, "_beanie_admin"),
    )
    process = ContainerProcess("ana", SlowStartClient(), gateway)
    process.notebook_id = "nb-slow"

    starting = asyncio.create_task(process.start())
    await asyncio.wait_for(started.wait(), 5.0)
    await process.kill()
    release.set()

    with pytest.raises(NotebookError, match="stopped") as raised:
        await starting
    assert raised.value.beanie_hint
    assert stopped == [("sess-slow", "stop")]

    entries = [
        doc
        async for doc in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False, "action": "notebook.start"}
        )
    ]
    assert len(entries) == 1
    assert entries[0]["status"] == "failed"
    assert entries[0]["error"] == "NotebookError"


async def test_gateway_records_stop_event_for_unknown_session_from_earlier_run(
    scratch_db: AsyncDatabase[Any],
) -> None:
    state = SimpleNamespace(journal=Journal(scratch_db))
    gateway = NotebookGateway(
        state,
        GATEWAY_TOKEN,
        sessions=ContainerSessionStore(lambda: scratch_db, "_beanie_admin"),
    )

    await gateway.event(
        {
            "event": "notebook_stop",
            "session": "old-session-42",
            "person": "forged-root",
            "reason": "reset",
        }
    )

    entries = [
        doc
        async for doc in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False, "action": "notebook.stop"}
        )
    ]
    assert len(entries) == 1
    assert entries[0]["user"] is None
    assert entries[0]["detail"]["session"] == "old-session-42"
    assert entries[0]["detail"]["reason"] == "reset"
    assert "earlier run" in repr(entries[0]["detail"]).lower()


async def test_gateway_stop_event_forgets_live_container_session(
    scratch_db: AsyncDatabase[Any],
) -> None:
    class SimpleStartClient:
        async def start(
            self, owner: str, notebook: str, **kw: Any
        ) -> dict[str, str]:
            return {"session": "sess-live-1"}

    state = SimpleNamespace(journal=Journal(scratch_db))
    gateway = NotebookGateway(
        state,
        GATEWAY_TOKEN,
        sessions=ContainerSessionStore(lambda: scratch_db, "_beanie_admin"),
    )
    process = ContainerProcess("ana", SimpleStartClient(), gateway)
    process.notebook_id = "nb-live"
    await process.start()
    assert process.alive is True
    starts = [
        doc
        async for doc in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False, "action": "notebook.start"}
        )
    ]
    assert len(starts) == 1
    assert starts[0]["status"] == "done"

    await gateway.event(
        {
            "event": "notebook_stop",
            "session": "sess-live-1",
            "reason": "idle",
        }
    )
    assert process.alive is False

    entries = [
        doc
        async for doc in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False, "action": "notebook.stop"}
        )
    ]
    assert len(entries) == 1
    assert entries[0]["user"] == "ana"
    assert entries[0]["status"] == "done"
    assert entries[0]["detail"] == {
        "notebook": "nb-live",
        "session": "sess-live-1",
        "reason": "idle",
    }


async def test_gateway_journal_finish_is_noop_when_entry_or_journal_missing(
    scratch_db: AsyncDatabase[Any],
) -> None:
    gw_with_journal = NotebookGateway(
        SimpleNamespace(journal=Journal(scratch_db)), GATEWAY_TOKEN
    )
    await gw_with_journal.journal_finish(None, ok=True)

    gw_without_journal = NotebookGateway(
        SimpleNamespace(journal=None), GATEWAY_TOKEN
    )
    await gw_without_journal.journal_finish("unused-entry", ok=False)

    entries = [
        doc
        async for doc in scratch_db[journal_collection("_beanie_admin")].find(
            {"security": False}
        )
    ]
    assert entries == []


# -- oversized cell output line and chart output count cap ---------------------


async def test_oversized_cell_output_reports_error_and_keeps_notebook_process_alive(
    scratch_db: AsyncDatabase[Any],
) -> None:
    proc = NotebookProcess(
        server_dsn(),
        scratch_db.name,
        [],
        login_check=fine_login,
        max_line=4096,
    )
    await proc.start()
    try:
        first = await proc.run("c1", "keep = 42\nkeep", 15.0)
        assert first.status == "ok"
        assert first.outputs == [{"type": "text", "text": "42"}]

        big = await proc.run("c2", "'x' * 10000", 15.0)
        assert big.status == "error"
        assert big.note is not None
        assert "ended" not in big.note.lower()
        assert "variables are gone" not in big.note.lower()
        assert "output" in big.note.lower() or "size" in big.note.lower()
        assert proc.alive is True

        after = await proc.run("c3", "keep", 15.0)
        assert after.status == "ok"
        assert after.outputs == [{"type": "text", "text": "42"}]
    finally:
        await proc.kill()


async def test_read_line_or_oversized_drains_multi_chunk_and_eof_lines() -> (
    None
):
    reader = asyncio.StreamReader(limit=64)
    first_task = asyncio.create_task(
        NotebookProcess._read_line_or_oversized(reader)
    )
    reader.feed_data(b"a" * 80)
    await asyncio.sleep(0)
    reader.feed_data(b"a" * 80)
    await asyncio.sleep(0)
    reader.feed_data(b"a" * 80 + b"\nok\n" + b"b" * 160)
    reader.feed_eof()

    first, first_over = await first_task
    assert first is None
    assert first_over is True

    second, second_over = await NotebookProcess._read_line_or_oversized(reader)
    assert second == b"ok\n"
    assert second_over is False

    third, third_over = await NotebookProcess._read_line_or_oversized(reader)
    assert third is None
    assert third_over is True

    end, end_over = await NotebookProcess._read_line_or_oversized(reader)
    assert end is None
    assert end_over is False


def test_chart_caps_number_of_outputs_per_cell_with_chart_error_and_hint() -> (
    None
):
    chart = Chart()
    for _ in range(50):
        chart.bar({"a": 1})
    assert len(chart.sink) == 50

    for call in (
        lambda: chart.bar({"a": 1}),
        lambda: chart.line({"a": 1, "b": 2}),
        lambda: chart.hist([1, 2, 3]),
    ):
        with pytest.raises(ChartError) as raised:
            call()
        assert (
            "chart" in str(raised.value).lower()
            or "output" in str(raised.value).lower()
        )
        assert raised.value.beanie_hint
        assert len(chart.sink) == 50


# -- local notebook start NotImplementedError and OSError wrapping -------------


def test_local_notebook_start_wraps_not_implemented_error_as_notebook_error_with_hint() -> (
    None
):
    class NoSubprocessLoop(asyncio.SelectorEventLoop):
        async def subprocess_exec(self, *args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError

    async def start_proc() -> None:
        proc = NotebookProcess(server_dsn(), None, [], login_check=fine_login)
        await proc.start()

    with (
        pytest.raises(NotebookError) as raised,
        asyncio.Runner(loop_factory=NoSubprocessLoop) as runner,
    ):
        runner.run(start_proc())
    assert isinstance(raised.value.__cause__, NotImplementedError)
    assert raised.value.beanie_hint
    hint_lower = raised.value.beanie_hint.lower()
    assert "--reload" in hint_lower or "container" in hint_lower


def test_local_notebook_start_wraps_os_error_as_notebook_error_with_hint() -> (
    None
):
    class OsErrorSubprocessLoop(asyncio.SelectorEventLoop):
        async def subprocess_exec(self, *args: Any, **kwargs: Any) -> Any:
            raise OSError("cannot spawn child process")

    async def start_proc() -> None:
        proc = NotebookProcess(server_dsn(), None, [], login_check=fine_login)
        await proc.start()

    with (
        pytest.raises(NotebookError) as raised,
        asyncio.Runner(loop_factory=OsErrorSubprocessLoop) as runner,
    ):
        runner.run(start_proc())
    assert isinstance(raised.value.__cause__, OSError)
    assert "cannot spawn child process" in str(raised.value)
    assert raised.value.beanie_hint


# -- run id correlation, cancel safety, and concurrent busy response -----------


async def test_cancelled_cell_run_does_not_deliver_stale_output_to_next_run(
    local_books: LocalNotebooks,
) -> None:
    book = local_books.create("me")
    cell = book.cells[0]
    book.set_code(cell.id, "'warm'")
    warm = await book.run(cell.id)
    assert warm.status == "ok"

    book.set_code(
        cell.id, "import asyncio\nawait asyncio.sleep(1.0)\n'OLD RUN'"
    )
    task = asyncio.create_task(book.run(cell.id))
    for _ in range(100):
        if book.running == cell.id:
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.2)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    book.set_code(cell.id, "'NEW CODE'")
    assert isinstance(book.process, NotebookProcess)
    book.process._inbox.put_nowait(
        {
            "type": "done",
            "id": "stale-run-id",
            "status": "ok",
            "outputs": [{"type": "text", "text": "'STALE'"}],
        }
    )
    result = await book.run(cell.id)
    assert result.status == "ok"
    assert result.outputs == [{"type": "text", "text": "'NEW CODE'"}]


async def test_runner_replies_busy_instead_of_dropping_concurrent_run() -> (
    None
):
    class SerializingChannel:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []
            self.got = asyncio.Event()

        def send(self, message: dict[str, Any]) -> None:
            json.dumps(message, ensure_ascii=True)
            self.sent.append(message)
            self.got.set()

    channel = SerializingChannel()
    inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    chart = Chart()
    run1_started = asyncio.Event()
    allow_run1_finish = asyncio.Event()
    namespace: dict[str, Any] = {
        "__name__": "__notebook__",
        "chart": chart,
        "run1_started": run1_started,
        "allow_run1_finish": allow_run1_finish,
    }

    async def wait_for_done(run_id: str) -> dict[str, Any]:
        while True:
            found = next(
                (
                    msg
                    for msg in channel.sent
                    if msg.get("type") == "done" and msg.get("id") == run_id
                ),
                None,
            )
            if found is not None:
                return found
            channel.got.clear()
            waiter = asyncio.create_task(channel.got.wait())
            done, _ = await asyncio.wait(
                {serving, waiter},
                timeout=3.0,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if waiter not in done:
                waiter.cancel()
            if serving.done():
                await serving
            if not done:
                raise AssertionError(
                    f"timed out waiting for done message for {run_id!r}"
                )

    serving = asyncio.create_task(
        _serve_cells(channel, inbox, namespace, [], chart, LIMITS)
    )
    try:
        await inbox.put(
            {
                "op": "run",
                "id": "run-1",
                "code": (
                    "run1_started.set()\n"
                    "await allow_run1_finish.wait()\n"
                    "'first'"
                ),
            }
        )
        await asyncio.wait_for(run1_started.wait(), 5.0)
        await inbox.put({"op": "noop"})
        await inbox.put({"op": "run", "id": "run-2", "code": "'second'"})
        run2 = await wait_for_done("run-2")
        allow_run1_finish.set()
        run1 = await wait_for_done("run-1")
    finally:
        allow_run1_finish.set()
        await inbox.put({"op": "exit"})
        await asyncio.wait_for(serving, 5.0)

    assert run2["status"] == "busy"
    assert run2["error"] is not None
    assert "busy" in run2["error"]["message"].lower()
    assert run1["status"] == "ok"
    assert run1["outputs"] == [{"type": "text", "text": "'first'"}]


async def test_cell_timeout_fires_despite_unrelated_inbox_messages(
    scratch_db: AsyncDatabase[Any],
) -> None:
    proc = NotebookProcess(
        server_dsn(),
        scratch_db.name,
        [],
        login_check=fine_login,
    )
    await proc.start()
    stop_noise = asyncio.Event()

    async def feed_noise() -> None:
        while not stop_noise.is_set():
            proc._inbox.put_nowait({"type": "log", "text": "keepalive"})
            await asyncio.sleep(0.15)

    feeder = asyncio.create_task(feed_noise())
    try:
        result = await asyncio.wait_for(
            proc.run("c1", "import asyncio\nawait asyncio.sleep(5)", 0.4),
            timeout=1.5,
        )
    finally:
        stop_noise.set()
        feeder.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await feeder
        await proc.kill()

    assert result.status == "timeout"
    assert result.note is not None
    assert "0.4 seconds" in result.note


# -- unserializable cell output keeps runner alive -----------------------------


async def test_runner_survives_unserializable_cell_output_and_keeps_variables() -> (
    None
):
    class SerializingChannel:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []
            self.got = asyncio.Event()

        def send(self, message: dict[str, Any]) -> None:
            json.dumps(message, ensure_ascii=True)
            self.sent.append(message)
            self.got.set()

    channel = SerializingChannel()
    inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    chart = Chart()
    namespace: dict[str, Any] = {"__name__": "__notebook__", "chart": chart}

    async def send_and_wait(msg: dict[str, Any]) -> None:
        channel.got.clear()
        await inbox.put(msg)
        while not any(
            m.get("type") == "done" and m.get("id") == msg["id"]
            for m in channel.sent
        ):
            waiter = asyncio.create_task(channel.got.wait())
            done, _ = await asyncio.wait(
                {serving, waiter},
                timeout=5.0,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if waiter not in done:
                waiter.cancel()
            if serving.done():
                await serving
            channel.got.clear()

    serving = asyncio.create_task(
        _serve_cells(channel, inbox, namespace, [], chart, LIMITS)
    )
    await send_and_wait({"op": "run", "id": "r1", "code": "kept = 99\nkept"})
    await send_and_wait(
        {
            "op": "run",
            "id": "r2",
            "code": "chart.sink.append({'type': 'text', 'text': object()})",
        }
    )
    await send_and_wait({"op": "run", "id": "r3", "code": "kept"})
    await inbox.put({"op": "exit"})
    await asyncio.wait_for(serving, 5.0)

    done_by_id = {
        msg["id"]: msg for msg in channel.sent if msg.get("type") == "done"
    }
    assert done_by_id["r1"]["status"] == "ok"
    assert done_by_id["r2"]["status"] == "error"
    assert done_by_id["r2"]["error"] is not None
    assert "output" in done_by_id["r2"]["error"]["message"].lower()
    assert done_by_id["r3"]["status"] == "ok"
    assert done_by_id["r3"]["outputs"] == [{"type": "text", "text": "99"}]
