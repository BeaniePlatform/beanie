"""Feature tests for notebook process startup diagnostics, table cleaning, and stop/start races."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import NotebookError
from beanie.notebook import _session as session_module
from beanie.notebook._kernel.chart import Chart
from beanie.notebook._limits import LIMITS
from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin import _notebook_runner as runner
from beanie.platform.admin._notebook_store import FileStore
from beanie.platform.admin._notebooks import (
    Notebook,
    NotebookProcess,
    clean_outputs,
    clean_table,
    notebook_modules,
)
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, open_admin_client
from tests.support.database import (
    dsn_with_database,
    scratch_database,
    server_dsn,
)
from tests.support.notebook_runner import (
    FakeChannel,
    LocalNotebooks,
    fine_login,
    is_client_closed,
    open_mongo_clients,
    remove_sys_path,
    use_local_notebooks,
    with_sys_path,
    write_importable_module,
)

pytestmark = pytest.mark.feature


@pytest.fixture(autouse=True)
def _clean_session() -> Any:
    session_module.forget()
    yield
    session_module.forget()


@pytest.fixture
async def scratch_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database() as db:
        yield db


class _MainDefinedWidget:
    __module__ = "__main__"


class _ImportableWidget:
    pass


@dataclass(frozen=True)
class _ViewStub:
    model: type[Any]


@dataclass(frozen=True)
class _CatalogStub:
    views: dict[str, _ViewStub]


def test_notebook_modules_warns_only_when_skipping_main_models(
    caplog: pytest.LogCaptureFixture,
) -> None:
    importable_only = _CatalogStub(
        views={"importable_widgets": _ViewStub(model=_ImportableWidget)}
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.admin"):
        clean_modules = notebook_modules(importable_only)
    assert clean_modules == [_ImportableWidget.__module__]
    assert caplog.records == []

    mixed = _CatalogStub(
        views={
            "main_widgets": _ViewStub(model=_MainDefinedWidget),
            "main_widgets_again": _ViewStub(model=_MainDefinedWidget),
            "importable_widgets": _ViewStub(model=_ImportableWidget),
            "importable_widgets_again": _ViewStub(model=_ImportableWidget),
        }
    )
    with caplog.at_level(logging.WARNING, logger="beanie.platform.admin"):
        modules = notebook_modules(mixed)
    assert modules == [_ImportableWidget.__module__]
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "_MainDefinedWidget" in text
        and "__main__" in text
        and "module" in text.lower()
        for text in messages
    ), f"expected warning for __main__ model, got {messages!r}"


@pytest.mark.parametrize("reserved_name", ["agg", "chart"])
async def test_prepare_rejects_model_colliding_with_reserved_name(
    tmp_path: Path,
    scratch_db: AsyncDatabase[Any],
    monkeypatch: Any,
    reserved_name: str,
) -> None:
    module_name = f"nb_reserved_collision_{reserved_name}"
    write_importable_module(
        tmp_path,
        module_name,
        "from beanie import Document\n\n"
        f"class {reserved_name}(Document):\n"
        "    label: str\n\n"
        "    class Settings:\n"
        f'        name = "reserved_{reserved_name}"\n',
    )
    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    before = open_mongo_clients()
    try:
        with pytest.raises(NotebookError) as raised:
            await runner.prepare(Chart())
        message = str(raised.value)
        assert reserved_name in message
        assert "reserved" in message.lower() or "collid" in message.lower()
        assert raised.value.beanie_hint is not None
        assert "rename" in raised.value.beanie_hint.lower()
        assert "db" not in raised.value.beanie_hint.lower()
    finally:
        remove_sys_path(added, [module_name])
    new_clients = [
        client
        for key, client in open_mongo_clients().items()
        if key not in before
    ]
    for client in new_clients:
        assert await is_client_closed(client)


async def test_prepare_accepts_document_named_db(
    tmp_path: Path,
    scratch_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_allowed_document_named_db"
    write_importable_module(
        tmp_path,
        module_name,
        "from beanie import Document\n\n"
        "class db(Document):\n"
        "    label: str\n\n"
        "    class Settings:\n"
        '        name = "allowed_db_docs"\n',
    )
    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    try:
        namespace, names, client = await runner.prepare(Chart())
        try:
            assert names == ["db"]
            assert namespace["db"].__name__ == "db"
            assert (
                namespace["db"].beanie_model.database().name == scratch_db.name
            )
        finally:
            session_module.forget()
            await client.close()
    finally:
        remove_sys_path(added, [module_name])


async def test_prepare_rejects_duplicate_model_names_across_modules(
    tmp_path: Path,
    scratch_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    first_module = "nb_dup_ledger_alpha"
    second_module = "nb_dup_ledger_beta"
    write_importable_module(
        tmp_path,
        first_module,
        "from beanie import Document\n\n"
        "class Ledger(Document):\n"
        "    label: str\n\n"
        "    class Settings:\n"
        '        name = "ledger_alpha"\n',
    )
    write_importable_module(
        tmp_path,
        second_module,
        "from beanie import Document\n\n"
        "class Ledger(Document):\n"
        "    label: str\n\n"
        "    class Settings:\n"
        '        name = "ledger_beta"\n',
    )
    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv(
        "BEANIE_NOTEBOOK_MODELS", f"{first_module},{second_module}"
    )
    before = open_mongo_clients()
    try:
        with pytest.raises(NotebookError) as raised:
            await runner.prepare(Chart())
        message = str(raised.value)
        assert "Ledger" in message
        assert first_module in message
        assert second_module in message
        assert "duplicate" in message.lower() or "same name" in message.lower()
        assert raised.value.beanie_hint is not None
        assert "rename" in raised.value.beanie_hint.lower()
    finally:
        remove_sys_path(added, [first_module, second_module])
    new_clients = [
        client
        for key, client in open_mongo_clients().items()
        if key not in before
    ]
    for client in new_clients:
        assert await is_client_closed(client)


async def test_serve_failed_message_includes_exception_type_and_env_hint(
    tmp_path: Path,
    scratch_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_missing_env_setting"
    write_importable_module(
        tmp_path,
        module_name,
        "import os\nVALUE = os.environ['APP_SECRET_SETTING']\n",
    )
    added = with_sys_path(tmp_path)
    monkeypatch.delenv("APP_SECRET_SETTING", raising=False)
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    channel: Any = FakeChannel()
    try:
        await runner.serve(channel)
    finally:
        remove_sys_path(added, [module_name])
    assert len(channel.sent) == 1
    failed = channel.sent[0]
    assert failed["type"] == "failed"
    assert "KeyError" in failed["error"]
    assert "APP_SECRET_SETTING" in failed["error"]
    assert "environment" in failed["error"].lower()


async def test_serve_failed_message_preserves_notebook_error_hint(
    tmp_path: Path,
    scratch_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_serve_reserved_chart"
    write_importable_module(
        tmp_path,
        module_name,
        "from beanie import Document\n\n"
        "class chart(Document):\n"
        "    label: str\n\n"
        "    class Settings:\n"
        '        name = "serve_reserved_chart"\n',
    )
    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    channel: Any = FakeChannel()
    try:
        await runner.serve(channel)
    finally:
        remove_sys_path(added, [module_name])
    assert len(channel.sent) == 1
    failed = channel.sent[0]
    assert failed["type"] == "failed"
    assert "chart" in failed["error"]
    assert "rename" in failed["error"].lower()
    assert "environment" not in failed["error"].lower()


async def test_prepare_with_empty_models_builds_default_namespace(
    scratch_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", "")
    namespace, names, client = await runner.prepare(Chart())
    try:
        assert names == []
        assert "db" not in namespace
        assert {"__name__", "agg", "chart"} <= set(namespace)
    finally:
        await client.close()


async def test_notebook_process_start_reports_scrubbed_stderr_on_crash(
    tmp_path: Path,
) -> None:
    secret_uri = dsn_with_database("shop").replace(
        "://", "://reader:s3cretpw@", 1
    )
    module_name = "nb_crash_stderr_runner"
    write_importable_module(
        tmp_path,
        module_name,
        "import os, sys\n"
        "dsn = os.environ.get('BEANIE_NOTEBOOK_DSN', '')\n"
        "sys.stderr.write(f'ImportError: cannot import broken_dep for {dsn}\\n')\n"
        "sys.stderr.flush()\n"
        "raise SystemExit(1)\n",
    )
    added = with_sys_path(tmp_path)
    try:
        process = NotebookProcess(
            secret_uri,
            None,
            [],
            login_check=fine_login,
            runner=module_name,
        )
        with pytest.raises(NotebookError) as raised:
            await process.start()
        message = str(raised.value)
        assert "broken_dep" in message
        assert "s3cretpw" not in message
        assert raised.value.beanie_hint is not None
        assert "open the notebook again" in raised.value.beanie_hint.lower()
        assert not process.alive
    finally:
        remove_sys_path(added, [module_name])


async def test_notebook_process_start_keeps_bounded_stderr_tail_on_large_crash(
    tmp_path: Path,
) -> None:
    module_name = "nb_large_stderr_runner"
    write_importable_module(
        tmp_path,
        module_name,
        "import sys\n"
        "sys.stderr.write('HEAD_MARKER_FIRST_LINE\\n')\n"
        "sys.stderr.write('x' * 20000 + '\\n')\n"
        "sys.stderr.write('TAIL_MARKER: real root cause\\n')\n"
        "sys.stderr.flush()\n"
        "raise SystemExit(1)\n",
    )
    added = with_sys_path(tmp_path)
    try:
        process = NotebookProcess(
            server_dsn(),
            None,
            [],
            login_check=fine_login,
            runner=module_name,
        )
        with pytest.raises(NotebookError) as raised:
            await process.start()
        message = str(raised.value)
        assert "TAIL_MARKER: real root cause" in message
        assert "HEAD_MARKER_FIRST_LINE" not in message
        assert len(message) < 4096
        assert raised.value.beanie_hint is not None
        assert "open the notebook again" in raised.value.beanie_hint.lower()
        assert not process.alive
    finally:
        remove_sys_path(added, [module_name])


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "table", "columns": 5, "rows": []},
        {"type": "table", "columns": {"a": 1}, "rows": []},
        {"type": "table", "columns": "abc", "rows": []},
        {"type": "table", "columns": None, "rows": []},
        {"type": "table", "columns": ["a"], "rows": 7},
        {"type": "table", "columns": ["a"], "rows": {"a": 1}},
        {"type": "table", "columns": ["a"], "rows": ""},
        {"type": "table", "columns": ["a"], "rows": None},
    ],
)
def test_clean_table_rejects_malformed_columns_and_rows(
    payload: dict[str, Any],
) -> None:
    assert clean_table(payload, LIMITS) is None
    assert clean_outputs([payload], LIMITS) == []


def test_clean_table_validates_total_against_bool_negative_and_row_count() -> (
    None
):
    rows = [
        [{"text": "1", "kind": "int"}],
        [{"text": "2", "kind": "int"}],
    ]
    for bad_total in (True, False, -5, 0, 1):
        cleaned = clean_table(
            {
                "type": "table",
                "columns": ["n"],
                "rows": rows,
                "total": bad_total,
            },
            LIMITS,
        )
        assert cleaned is not None
        assert cleaned["total"] == 2
        assert type(cleaned["total"]) is int

    kept = clean_table(
        {"type": "table", "columns": ["n"], "rows": rows, "total": 10},
        LIMITS,
    )
    assert kept is not None
    assert kept["total"] == 10

    one_row = clean_table(
        {"type": "table", "columns": ["n"], "rows": rows[:1], "total": True},
        LIMITS,
    )
    assert one_row is not None
    assert one_row["total"] == 1
    assert type(one_row["total"]) is int

    empty_rows = clean_table(
        {"type": "table", "columns": ["n"], "rows": [], "total": False},
        LIMITS,
    )
    assert empty_rows is not None
    assert empty_rows["total"] == 0
    assert type(empty_rows["total"]) is int


async def test_stop_during_in_flight_start_prevents_cell_execution(
    tmp_path: Path,
    scratch_db: AsyncDatabase[Any],
) -> None:
    marker = tmp_path / "cell_executed.txt"
    in_login_check = asyncio.Event()
    release_login_check = asyncio.Event()

    async def slow_login_check(_uri: str) -> str | None:
        in_login_check.set()
        await release_login_check.wait()
        return None

    process = NotebookProcess(
        server_dsn(),
        scratch_db.name,
        [],
        login_check=slow_login_check,
    )
    book = Notebook("me", "Race", process, timeout=30.0, limits=LIMITS)
    cell = book.cells[0]
    book.set_code(
        cell.id,
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n1 + 1",
    )

    run_task = asyncio.create_task(book.run(cell.id))
    await asyncio.wait_for(in_login_check.wait(), timeout=5.0)

    stop_task = asyncio.create_task(book.stop())
    await asyncio.sleep(0)
    release_login_check.set()

    try:
        await asyncio.wait_for(stop_task, timeout=10.0)
        done = await asyncio.wait_for(run_task, timeout=10.0)
        assert done.status == "stopped"
        assert done.outputs == []
        assert not marker.exists()
        assert not book.started
        assert book.running is None
        assert not book.stopping

        next_cell = book.add_cell()
        book.set_code(next_cell.id, "2 + 2")
        next_done = await book.run(next_cell.id)
        assert next_done.status == "ok"
        assert next_done.count == 1
        assert next_done.outputs == [{"type": "text", "text": "4"}]
        assert next_done.reads_known is True
    finally:
        await book.close()


async def test_notebook_run_reports_error_with_hint_when_start_fails_without_stop(
    scratch_db: AsyncDatabase[Any],
) -> None:
    async def reject_login(_uri: str) -> str | None:
        await asyncio.sleep(0)
        return "write rights are forbidden"

    process = NotebookProcess(
        server_dsn(),
        scratch_db.name,
        [],
        login_check=reject_login,
    )
    book = Notebook("me", "BadLogin", process, timeout=30.0, limits=LIMITS)
    cell = book.cells[0]
    book.set_code(cell.id, "1 + 1")
    try:
        done = await book.run(cell.id)
        assert done.status == "error"
        assert done.note is not None
        assert "write rights are forbidden" in done.note
        assert "connection string" in done.note.lower()
        assert done.count == 1
        assert not book.started
    finally:
        await book.close()


async def test_stop_while_subprocess_is_starting_kills_process_before_running(
    tmp_path: Path,
) -> None:
    module_name = "nb_slow_ready_runner"
    write_importable_module(
        tmp_path,
        module_name,
        "import json, sys, time\n"
        "time.sleep(0.3)\n"
        "sys.stdout.write(json.dumps({'type': 'ready', 'models': []}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(10)\n",
    )
    added = with_sys_path(tmp_path)
    process = NotebookProcess(
        server_dsn(),
        None,
        [],
        login_check=fine_login,
        runner=module_name,
    )
    book = Notebook("me", "SlowReady", process, timeout=30.0, limits=LIMITS)
    cell = book.cells[0]
    book.set_code(cell.id, "1 + 1")
    try:
        run_task = asyncio.create_task(book.run(cell.id))
        await asyncio.sleep(0.1)
        stop_task = asyncio.create_task(book.stop())
        done = await asyncio.wait_for(run_task, timeout=10.0)
        await asyncio.wait_for(stop_task, timeout=10.0)
        assert done.status == "stopped"
        assert not process.alive
    finally:
        await book.close()
        remove_sys_path(added, [module_name])


async def test_kill_during_login_check_aborts_start(
    scratch_db: AsyncDatabase[Any],
) -> None:
    in_login_check = asyncio.Event()
    release_login_check = asyncio.Event()

    async def slow_login_check(_uri: str) -> str | None:
        in_login_check.set()
        await release_login_check.wait()
        return None

    process = NotebookProcess(
        server_dsn(),
        scratch_db.name,
        [],
        login_check=slow_login_check,
    )
    start_task = asyncio.create_task(process.start())
    await asyncio.wait_for(in_login_check.wait(), timeout=5.0)
    await process.kill()
    release_login_check.set()
    with pytest.raises(NotebookError, match="stopped while it started") as err:
        await asyncio.wait_for(start_task, timeout=5.0)
    assert err.value.beanie_hint is not None
    assert "start the notebook again" in err.value.beanie_hint.lower()
    assert not process.alive


@pytest.fixture
async def local_books(
    scratch_db: AsyncDatabase[Any],
) -> AsyncIterator[LocalNotebooks]:
    made = LocalNotebooks(
        server_dsn(), scratch_db.name, [], timeout=30.0, idle=3600.0
    )
    yield made
    await made.close()


async def test_stop_does_not_kill_a_new_cell_started_after_stopped_cell_ends(
    local_books: LocalNotebooks,
) -> None:
    book = local_books.create("me")
    first = book.cells[0]
    book.set_code(first.id, "1")
    warm = await book.run(first.id)
    assert warm.status == "ok"

    cell_a = book.add_cell()
    book.set_code(
        cell_a.id,
        "import asyncio\n"
        "try:\n"
        "    await asyncio.sleep(10)\n"
        "except asyncio.CancelledError:\n"
        "    await asyncio.sleep(0.03)\n",
    )
    cell_b = book.add_cell()
    book.set_code(cell_b.id, "import asyncio\nawait asyncio.sleep(3.5)\n99")

    run_a = asyncio.create_task(book.run(cell_a.id))
    while book.running != cell_a.id:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)

    stop_a = asyncio.create_task(book.stop())
    done_a = await asyncio.wait_for(run_a, timeout=10.0)
    assert done_a.status == "stopped"

    run_b = asyncio.create_task(book.run(cell_b.id))
    await asyncio.wait_for(stop_a, timeout=10.0)
    done_b = await asyncio.wait_for(run_b, timeout=10.0)
    assert done_b.status == "ok", done_b.note
    assert done_b.outputs == [{"type": "text", "text": "99"}]


async def test_stop_resets_execution_count_only_when_process_is_killed(
    local_books: LocalNotebooks,
) -> None:
    book = local_books.create("me")
    first = book.cells[0]
    book.set_code(first.id, "kept_value = 7\nkept_value")
    done_first = await book.run(first.id)
    assert done_first.status == "ok"
    assert done_first.count == 1

    graceful = book.add_cell()
    book.set_code(graceful.id, "import asyncio\nawait asyncio.sleep(30)")
    run_graceful = asyncio.create_task(book.run(graceful.id))
    while book.running != graceful.id:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    await book.stop()
    done_graceful = await asyncio.wait_for(run_graceful, timeout=10.0)
    assert done_graceful.status == "stopped"
    assert book.started

    after_graceful = book.add_cell()
    book.set_code(after_graceful.id, "kept_value")
    done_after_graceful = await book.run(after_graceful.id)
    assert done_after_graceful.status == "ok"
    assert done_after_graceful.count == 3

    stuck = book.add_cell()
    book.set_code(stuck.id, "while True:\n    pass")
    run_stuck = asyncio.create_task(book.run(stuck.id))
    while book.running != stuck.id:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.2)
    await book.stop()
    done_stuck = await asyncio.wait_for(run_stuck, timeout=15.0)
    assert done_stuck.status == "stopped"
    assert not book.started

    after_kill = book.add_cell()
    book.set_code(after_kill.id, "1 + 1")
    done_after_kill = await book.run(after_kill.id)
    assert done_after_kill.status == "ok"
    assert done_after_kill.count == 1


async def test_reap_evicts_idle_stored_notebook_from_memory_and_reloads(
    tmp_path: Path,
    scratch_db: AsyncDatabase[Any],
) -> None:
    store = FileStore(tmp_path)
    shelf = LocalNotebooks(
        server_dsn(),
        scratch_db.name,
        [],
        timeout=30.0,
        idle=0.5,
        store=store,
    )
    try:
        book = shelf.create("me", "Saved")
        book.set_code(book.cells[0].id, "40 + 2")
        done = await book.run(book.cells[0].id)
        assert done.status == "ok"
        assert book.started
        await shelf.save(book)
        assert book.revision is not None

        unsaved_started = shelf.create("me", "UnsavedStarted")
        unsaved_started.set_code(unsaved_started.cells[0].id, "1 + 1")
        unsaved_done = await unsaved_started.run(unsaved_started.cells[0].id)
        assert unsaved_done.status == "ok"
        assert unsaved_started.started
        assert unsaved_started.revision is None

        unstarted = shelf.create("me", "Unstarted")
        book.touched = unsaved_started.touched

        # Active notebook is not evicted before idle threshold.
        await shelf.reap()
        assert shelf.find("me", book.id) is book

        await asyncio.sleep(0.6)
        await shelf.reap()
        assert shelf.find("me", book.id) is None
        assert shelf.find("me", unsaved_started.id) is unsaved_started
        assert not unsaved_started.started
        assert shelf.find("me", unstarted.id) is unstarted
        assert not book.started

        await shelf.load_owner("me")
        reloaded = shelf.find("me", book.id)
        assert reloaded is not None
        assert reloaded.cells[0].code == "40 + 2"
    finally:
        await shelf.close()


async def test_notebook_process_start_times_out_and_kills_slow_runner(
    tmp_path: Path,
) -> None:
    module_name = "nb_start_timeout_runner"
    write_importable_module(
        tmp_path,
        module_name,
        "import time\ntime.sleep(10)\n",
    )
    added = with_sys_path(tmp_path)
    try:
        process = NotebookProcess(
            server_dsn(),
            None,
            [],
            login_check=fine_login,
            runner=module_name,
            start_seconds=0.15,
        )
        with pytest.raises(NotebookError) as raised:
            await process.start()
        assert "did not start in time" in str(raised.value)
        assert raised.value.beanie_hint is not None
        assert "open the notebook again" in raised.value.beanie_hint.lower()
        assert not process.alive
    finally:
        remove_sys_path(added, [module_name])


async def test_notebook_process_start_reports_scrubbed_failed_message(
    tmp_path: Path,
) -> None:
    secret_uri = dsn_with_database("shop").replace(
        "://", "://reader:s3cretpw@", 1
    )
    module_name = "nb_failed_start_runner"
    write_importable_module(
        tmp_path,
        module_name,
        "import json, os, sys\n"
        "dsn = os.environ.get('BEANIE_NOTEBOOK_DSN', '')\n"
        "sys.stdout.write(json.dumps({'type': 'failed', 'error': f'cannot connect to {dsn}'}) + '\\n')\n"
        "sys.stdout.flush()\n",
    )
    added = with_sys_path(tmp_path)
    try:
        process = NotebookProcess(
            secret_uri,
            None,
            [],
            login_check=fine_login,
            runner=module_name,
        )
        with pytest.raises(NotebookError) as raised:
            await process.start()
        message = str(raised.value)
        assert "could not connect or load your models" in message
        assert "s3cretpw" not in message
        assert raised.value.beanie_hint is not None
        assert (
            "fix the models or the connection"
            in raised.value.beanie_hint.lower()
        )
        assert not process.alive
    finally:
        remove_sys_path(added, [module_name])


async def test_notebook_pages_delete_removes_notebook_and_redirects(
    tmp_path: Path,
    scratch_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    config = AdminConfig(
        run=RunMode.LOCAL,
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
    )
    headers = {"X-CSRF-Token": csrf_token(KEY)}
    async with open_admin_client(scratch_db, config=config) as client:
        use_local_notebooks(client.app)
        created = await client.post("/notebook", headers=headers)
        assert created.status_code == 303
        notebook_id = created.headers["location"].rstrip("/").split("/")[-1]
        assert (
            client.app.state.admin.notebooks.find(None, notebook_id)
            is not None
        )

        deleted = await client.post(
            f"/notebook/{notebook_id}/delete", headers=headers
        )
        assert deleted.status_code == 303
        assert deleted.headers["location"].endswith("/notebook")
        assert client.app.state.admin.notebooks.find(None, notebook_id) is None
