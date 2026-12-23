"""Feature tests for the in-process notebook runner: compile, cell run, channel, listener, prepare, and serve."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import subprocess
import sys
import threading
import weakref
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure

from beanie.exceptions import NotebookError
from beanie.notebook import _session as session_module
from beanie.notebook._kernel import cell, values
from beanie.notebook._kernel.chart import Chart
from beanie.notebook._kernel.values import outputs_for
from beanie.notebook._limits import LIMITS
from beanie.platform.admin import _notebook_runner as runner
from tests.support.database import server_dsn
from tests.support.notebook_runner import (
    FakeChannel,
    is_client_closed,
    open_mongo_clients,
    remove_sys_path,
    with_sys_path,
    write_importable_module,
)
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature

PET_MODULE_SOURCE = (
    "from beanie import Document\n"
    "\n"
    "class Pet(Document):\n"
    "    name: str\n"
    "    legs: int = 4\n"
    "\n"
    "    class Settings:\n"
    '        name = "pets"\n'
)


@pytest.fixture(autouse=True)
def _clean_session() -> Iterator[None]:
    session_module.forget()
    yield
    session_module.forget()


@pytest.fixture
def pet_module(tmp_path: Path) -> Iterator[str]:
    name = "nb_runner_pets"
    write_importable_module(tmp_path, name, PET_MODULE_SOURCE)
    added = with_sys_path(tmp_path)
    try:
        yield name
    finally:
        remove_sys_path(added, [name])


async def _run_cell(
    code: str, namespace: dict[str, Any], chart: Chart
) -> tuple[list[dict[str, Any]], dict[str, str] | None]:
    sink: list[dict[str, Any]] = []
    chart.sink = sink
    error = await cell.run_cell(code, namespace, sink, LIMITS, outputs_for)
    return sink, error


@pytest.fixture
def set_runner_env(monkeypatch: Any) -> Callable[..., None]:
    def apply(database: str, models: str, dsn: str | None = None) -> None:
        monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", dsn or server_dsn())
        monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", database)
        monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", models)

    return apply


async def _wait_for(channel: FakeChannel, count: int) -> None:
    for _ in range(600):
        if len(channel.sent) >= count:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"only {len(channel.sent)} messages: {channel.sent}")


async def _session(
    channel: FakeChannel, *messages: str | dict[str, Any]
) -> list[dict[str, Any]]:
    task = asyncio.create_task(runner.serve(channel))
    answers = 0
    for message in messages:
        channel.feed(message)
        if isinstance(message, dict) and message.get("op") == "run":
            answers += 1
            await _wait_for(channel, 1 + answers)
    if not task.done():
        await asyncio.sleep(0.1)
    channel.feed({"op": "exit"})
    await asyncio.wait_for(task, 60)
    return channel.sent


def test_a_cell_without_statements_has_no_value_expression() -> None:
    body, tail = cell.compile_cell("")
    assert tail is None
    assert body is not None


async def test_a_last_expression_is_split_off_from_the_statements() -> None:
    body, tail = cell.compile_cell("x = 1\nx + 1")
    assert tail is not None
    namespace: dict[str, Any] = {}
    await cell.evaluate(body, namespace)
    assert namespace["x"] == 1
    assert await cell.evaluate(tail, namespace) == 2


def test_a_cell_that_ends_in_a_statement_has_no_tail() -> None:
    _, tail = cell.compile_cell("x = 1")
    assert tail is None


async def test_evaluate_awaits_a_coroutine_and_returns_a_plain_value() -> None:
    body, tail = cell.compile_cell("import asyncio\nawait asyncio.sleep(0)")
    namespace: dict[str, Any] = {}
    await cell.evaluate(body, namespace)
    assert tail is not None
    assert await cell.evaluate(tail, namespace) is None
    _, plain = cell.compile_cell("2 + 3")
    assert plain is not None
    assert await cell.evaluate(plain, {}) == 5


async def test_a_syntax_error_is_reported_as_the_error_of_the_cell() -> None:
    sink, error = await _run_cell("def (", {}, Chart())
    assert sink == []
    assert error is not None
    assert error["name"] == "SyntaxError"
    assert "def" in error["trace"]


async def test_an_exception_shows_only_the_frames_of_the_cell() -> None:
    code = "def f():\n    raise ValueError('bad value')\nf()"
    _, error = await _run_cell(code, {}, Chart())
    assert error is not None
    assert error["name"] == "ValueError"
    assert error["message"] == "bad value"
    assert "in f" in error["trace"]
    assert "notebook_runner" not in error["trace"]


def _failure_of(error: BaseException) -> dict[str, str]:
    try:
        raise error
    except BaseException as raised:
        return cell.failure(raised)


def test_failure_of_an_error_that_never_ran_a_cell_frame_is_its_own_line() -> (
    None
):
    error = _failure_of(KeyError("k"))
    assert error["name"] == "KeyError"
    assert error["trace"].strip() == "KeyError: 'k'"


async def test_the_value_of_the_last_expression_is_shown() -> None:
    sink, error = await _run_cell("1 + 1", {}, Chart())
    assert error is None
    assert sink == [{"type": "text", "text": "2"}]


async def test_a_cell_with_no_value_shows_nothing() -> None:
    sink, error = await _run_cell("x = 5", {}, Chart())
    assert error is None
    assert sink == []


async def test_printed_text_is_collected_by_stream() -> None:
    code = "import sys\nprint('hello')\nprint('oops', file=sys.stderr)"
    sink, error = await _run_cell(code, {}, Chart())
    assert error is None
    assert sink == [
        {"type": "stream", "name": "stdout", "text": "hello\n"},
        {"type": "stream", "name": "stderr", "text": "oops\n"},
    ]


async def test_output_before_an_exception_is_kept_with_the_error() -> None:
    sink, error = await _run_cell("print('a')\n1/0", {}, Chart())
    assert sink == [{"type": "stream", "name": "stdout", "text": "a\n"}]
    assert error is not None
    assert error["name"] == "ZeroDivisionError"


async def test_the_namespace_is_shared_between_cells() -> None:
    namespace: dict[str, Any] = {}
    await _run_cell("total = 40", namespace, Chart())
    sink, _ = await _run_cell("total + 2", namespace, Chart())
    assert "42" in json.dumps(sink)


async def test_a_chart_drawn_in_a_cell_lands_in_that_cells_output() -> None:
    chart = Chart()
    sink, error = await _run_cell(
        'chart.bar({"a": 3, "b": 4})', {"chart": chart}, chart
    )
    assert error is None
    assert [item["type"] for item in sink] == ["chart"]


def test_the_channel_reads_and_writes_on_copies_of_stdin_and_stdout() -> None:
    script = (
        "import json, os\n"
        "from beanie.platform.admin._notebook_runner import Channel\n"
        "ch = Channel()\n"
        "os.write(1, b'noise-to-devnull\\n')\n"
        "ch.send({'type': 'ready', 'models': ['Pet'], 'ss': 'e\\u0301'})\n"
        "lines = list(ch.reader)\n"
        "ch.send({'type': 'echo', 'lines': lines})\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        input='{"op": "exit"}\n',
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert json.loads(lines[0]) == {
        "type": "ready",
        "models": ["Pet"],
        "ss": "e\u0301",
    }
    assert json.loads(lines[1]) == {
        "type": "echo",
        "lines": ['{"op": "exit"}\n'],
    }
    assert "noise-to-devnull" not in done.stdout


def test_main_serves_a_channel_and_returns(
    scratch_db: AsyncDatabase[Any],
) -> None:
    env = dict(os.environ)
    env["BEANIE_NOTEBOOK_DSN"] = server_dsn()
    env["BEANIE_NOTEBOOK_DATABASE"] = scratch_db.name
    env["BEANIE_NOTEBOOK_MODELS"] = ""
    done = subprocess.run(
        [sys.executable, "-m", "beanie.platform.admin._notebook_runner"],
        input='{"op": "exit"}\n',
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    first = json.loads(done.stdout.splitlines()[0])
    assert first == {"type": "ready", "models": []}


async def test_listen_passes_objects_and_skips_the_rest() -> None:
    channel = FakeChannel()
    inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    runner.listen(channel, asyncio.get_running_loop(), inbox)
    channel.feed("this is not json")
    channel.feed("[1, 2]")
    channel.feed({"op": "run", "id": 1})
    channel.close()
    assert await asyncio.wait_for(inbox.get(), 5) == {"op": "run", "id": 1}
    assert await asyncio.wait_for(inbox.get(), 5) is None


@pytest.fixture
async def prepare() -> AsyncIterator[Callable[[Chart], Any]]:
    opened: list[Any] = []

    async def make(chart: Chart) -> tuple[dict[str, Any], list[str]]:
        namespace, names, client = await runner.prepare(chart)
        opened.append(client)
        return namespace, names

    yield make
    for client in opened:
        await client.close()


async def test_prepare_loads_the_models_and_hides_the_connection(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
    prepare: Callable[[Chart], Any],
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    chart = Chart()
    namespace, names = await prepare(chart)
    assert names == ["Pet"]
    assert namespace["Pet"].__name__ == "Pet"
    assert namespace["chart"] is chart
    assert namespace["__name__"] == "__notebook__"
    assert "db" not in namespace
    assert namespace["Pet"].beanie_model.database().name == scratch_db.name
    assert "agg" in namespace
    for key in (
        "BEANIE_NOTEBOOK_DSN",
        "BEANIE_NOTEBOOK_DATABASE",
        "BEANIE_NOTEBOOK_MODELS",
    ):
        assert key not in os.environ


async def test_prepare_without_models_gives_a_bare_namespace(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    prepare: Callable[[Chart], Any],
) -> None:
    set_runner_env(scratch_db.name, "")
    namespace, names = await prepare(Chart())
    assert names == []
    assert "db" not in namespace
    assert (await session_module.setup()).db.name == scratch_db.name
    assert "Pet" not in namespace


async def test_prepare_takes_the_database_of_the_uri_when_none_is_named(
    monkeypatch: Any,
    set_runner_env: Callable[..., None],
    prepare: Callable[[Chart], Any],
) -> None:
    set_runner_env("", "", dsn=closed_dsn("inuri"))
    monkeypatch.delenv("BEANIE_DB", raising=False)
    namespace, _ = await prepare(Chart())
    assert "db" not in namespace
    assert (await session_module.setup()).db.name == "inuri"


async def test_serve_says_ready_then_answers_a_run(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    sent = await _session(
        FakeChannel(),
        {"op": "run", "id": "c1", "code": "print('hi')\n6 * 7"},
        {"op": "noop"},
    )
    assert sent[0] == {"type": "ready", "models": ["Pet"]}
    done = sent[1]
    assert done["type"] == "done"
    assert done["id"] == "c1"
    assert done["status"] == "ok"
    assert done["error"] is None
    assert done["outputs"][0]["text"] == "hi\n"
    assert "42" in json.dumps(done["outputs"])
    assert len(sent) == 2


async def test_serve_reports_a_failed_cell_as_status_error(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    sent = await _session(FakeChannel(), {"op": "run", "id": 2, "code": "1/0"})
    assert sent[1]["status"] == "error"
    assert sent[1]["error"]["name"] == "ZeroDivisionError"


async def test_serve_runs_a_message_without_code_as_an_empty_cell(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    sent = await _session(FakeChannel(), {"op": "run", "id": 3})
    assert sent[1]["status"] == "ok"
    assert sent[1]["outputs"] == []


async def test_serve_keeps_the_names_of_one_cell_for_the_next(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    sent = await _session(
        FakeChannel(),
        {"op": "run", "id": 1, "code": "n = 5"},
        {"op": "run", "id": 2, "code": "n * 2"},
    )
    assert "10" in json.dumps(sent[2]["outputs"])


async def test_serve_says_failed_when_the_connection_cannot_be_made(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
) -> None:
    set_runner_env(scratch_db.name, "no.such.module.at.all")
    sent = await _session(FakeChannel())
    assert [m["type"] for m in sent] == ["failed"]
    assert sent[0]["error"]


async def test_serve_ends_when_the_panel_closes_the_pipe(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    channel = FakeChannel()
    channel.close()
    await asyncio.wait_for(runner.serve(channel), 60)
    assert [m["type"] for m in channel.sent] == ["ready"]


async def test_cancel_stops_a_running_cell_and_keeps_its_output(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    channel = FakeChannel()
    task = asyncio.create_task(runner.serve(channel))
    await _wait_for(channel, 1)
    code = (
        "import asyncio\nprint('begin', flush=True)\nawait asyncio.sleep(60)"
    )
    channel.feed({"op": "run", "id": "slow", "code": code})
    await asyncio.sleep(0.5)
    channel.feed({"op": "cancel"})
    await _wait_for(channel, 2)
    done = channel.sent[1]
    assert done["id"] == "slow"
    assert done["status"] == "stopped"
    assert done["error"] is None
    channel.feed({"op": "exit"})
    await asyncio.wait_for(task, 10)


async def test_other_messages_during_a_cell_do_not_disturb_it(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    channel = FakeChannel()
    task = asyncio.create_task(runner.serve(channel))
    await _wait_for(channel, 1)
    code = "import asyncio\nawait asyncio.sleep(0.6)\n'finished'"
    channel.feed({"op": "run", "id": "w", "code": code})
    await asyncio.sleep(0.2)
    channel.feed({"op": "ping"})
    await _wait_for(channel, 2)
    assert channel.sent[1]["status"] == "ok"
    assert "finished" in json.dumps(channel.sent[1]["outputs"])
    channel.feed({"op": "exit"})
    await asyncio.wait_for(task, 10)


@pytest.mark.parametrize("ending", ["exit", "close"])
async def test_exit_or_a_closed_pipe_during_a_cell_ends_the_process(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
    ending: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    channel = FakeChannel()
    task = asyncio.create_task(runner.serve(channel))
    await _wait_for(channel, 1)
    channel.feed(
        {
            "op": "run",
            "id": "x",
            "code": "import asyncio\nawait asyncio.sleep(60)",
        }
    )
    await asyncio.sleep(0.3)
    if ending == "exit":
        channel.feed({"op": "exit"})
    else:
        channel.close()
    await asyncio.wait_for(task, 10)
    assert [m["type"] for m in channel.sent] == ["ready"]


def test_the_listener_thread_is_a_daemon() -> None:
    before = set(threading.enumerate())
    channel = FakeChannel()

    async def go() -> list[threading.Thread]:
        runner.listen(channel, asyncio.get_running_loop(), asyncio.Queue())
        await asyncio.sleep(0)
        new = [t for t in threading.enumerate() if t not in before]
        channel.close()
        return new

    new = asyncio.run(go())
    assert new
    assert all(thread.daemon for thread in new)


def test_clients_survives_a_weak_proxy_whose_object_is_gone() -> None:
    class Thing:
        pass

    thing = Thing()
    proxy = weakref.proxy(thing)
    del thing
    gc.collect()
    assert proxy is not None
    assert isinstance(open_mongo_clients(), dict)


@pytest.mark.parametrize("ending", ["exit", "close"])
async def test_serve_closes_its_connection_when_it_ends(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
    ending: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    before = open_mongo_clients()
    channel = FakeChannel()
    if ending == "close":
        channel.close()
        await asyncio.wait_for(runner.serve(channel), 60)
    else:
        await _session(channel)
    made = [c for key, c in open_mongo_clients().items() if key not in before]
    assert len(made) == 1
    assert await is_client_closed(made[0])


def test_the_reader_thread_ends_quietly_when_the_loop_is_already_closed() -> (
    None
):
    script = (
        "import asyncio, threading\n"
        "from beanie.platform.admin import _notebook_runner as runner\n"
        "from tests.support.notebook_runner import FakeChannel\n"
        "raised = []\n"
        "threading.excepthook = lambda args: raised.append(str(args.exc_value))\n"
        "loop = asyncio.new_event_loop()\n"
        "loop.close()\n"
        "channel = FakeChannel()\n"
        "channel.feed({'op': 'noop'})\n"
        "channel.close()\n"
        "before = set(threading.enumerate())\n"
        "runner.listen(channel, loop, asyncio.Queue())\n"
        "for t in set(threading.enumerate()) - before:\n"
        "    t.join(5)\n"
        "assert raised == [], raised\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_the_reader_thread_does_not_hide_another_runtime_error() -> None:
    script = (
        "import asyncio, threading\n"
        "from beanie.platform.admin import _notebook_runner as runner\n"
        "from tests.support.notebook_runner import FakeChannel\n"
        "class BrokenLoop:\n"
        "    def is_closed(self): return False\n"
        "    def call_soon_threadsafe(self, *args):\n"
        "        raise RuntimeError('something else is wrong')\n"
        "raised = []\n"
        "threading.excepthook = lambda args: raised.append(str(args.exc_value))\n"
        "channel = FakeChannel()\n"
        "channel.feed({'op': 'noop'})\n"
        "channel.close()\n"
        "before = set(threading.enumerate())\n"
        "runner.listen(channel, BrokenLoop(), asyncio.Queue())\n"
        "for t in set(threading.enumerate()) - before:\n"
        "    t.join(5)\n"
        "assert raised == ['something else is wrong'], raised\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def _bad_login() -> str:
    return server_dsn().replace("://", "://nobody:wrong@", 1)


async def test_serve_closes_its_connection_when_it_cannot_start_after_contact(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module, dsn=_bad_login())
    before = open_mongo_clients()
    sent = await _session(FakeChannel())
    assert [m["type"] for m in sent] == ["failed"]
    made = [c for key, c in open_mongo_clients().items() if key not in before]
    assert len(made) == 1
    assert await is_client_closed(made[0])


async def test_prepare_closes_its_connection_when_it_fails_after_contact(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    set_runner_env(scratch_db.name, pet_module, dsn=_bad_login())
    before = open_mongo_clients()
    with pytest.raises(OperationFailure):
        await runner.prepare(Chart())
    made = [c for key, c in open_mongo_clients().items() if key not in before]
    assert len(made) == 1
    assert await is_client_closed(made[0])


async def test_prepare_registers_scrubber_before_truncation(
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    prepare: Callable[[Chart], Any],
) -> None:
    secret = "SuperSecretPass99"
    auth_dsn = server_dsn().replace("://", f"://reader:{secret}@", 1)
    set_runner_env(scratch_db.name, "", dsn=auth_dsn)
    try:
        await prepare(Chart())
        assert values.current_scrubber() is not None
        # 36 + 17 = 53 > 50 unscrubbed (straddles cut); 36 + 14 = 50 scrubbed (fits intact).
        cut_text = values.cut("a" * 36 + secret, 50)
        assert "[login hidden]" in cut_text
        assert secret not in cut_text
        assert "SuperS" not in cut_text
    finally:
        values.use_scrubber(None)


async def test_prepare_exposes_client_global_and_rejects_model_named_client(
    tmp_path: Path,
    set_runner_env: Callable[..., None],
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
    prepare: Callable[[Chart], Any],
) -> None:
    set_runner_env(scratch_db.name, pet_module)
    namespace, _ = await prepare(Chart())
    assert "client" in namespace
    assert isinstance(namespace["client"], AsyncMongoClient)
    assert namespace["client"] is (await session_module.setup()).client

    bad_mod = "nb_runner_client_collision"
    write_importable_module(
        tmp_path,
        bad_mod,
        "from beanie import Document\n\n"
        "class client(Document):\n"
        "    title: str\n",
    )
    added = with_sys_path(tmp_path)
    try:
        set_runner_env(scratch_db.name, bad_mod)
        with pytest.raises(NotebookError) as caught:
            await prepare(Chart())
        assert "client" in str(caught.value)
        assert "reserved notebook name" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "client" in caught.value.beanie_hint
    finally:
        remove_sys_path(added, [bad_mod])
