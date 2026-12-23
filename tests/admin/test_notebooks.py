"""Feature tests for local notebook child processes, cell lifecycle, output cleaning, export, and login scrubbing."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import (
    CellNotFoundError,
    NotebookBusyError,
    NotebookError,
)
from beanie.notebook._limits import LIMITS, NotebookLimits
from beanie.platform.admin import _notebooks as notebooks
from beanie.platform.admin._notebooks import (
    Notebook,
    NotebookCell,
    NotebookProcess,
    Notebooks,
    child_env,
    clean_cell,
    clean_outputs,
    to_ipynb,
)
from tests.support.database import dsn_with_database, server_dsn
from tests.support.notebook_runner import (
    LocalNotebooks,
    fine_login,
    remove_sys_path,
    with_sys_path,
    write_importable_module,
)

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

OWN_ORDER_SOURCE = (
    "from decimal import Decimal\n"
    "from beanie import Document\n"
    "from beanie.actions import Insert, before_event\n"
    "\n"
    "class OwnOrder(Document):\n"
    "    total: Decimal\n"
    "    note: str = ''\n"
    "\n"
    "    class Settings:\n"
    '        name = "own_orders"\n'
    "\n"
    "    def shout(self) -> str:\n"
    "        return f'order:{self.total}'\n"
    "\n"
    "    @before_event(Insert)\n"
    "    def stamp(self) -> None:\n"
    "        self.note = 'stamped'\n"
)


@pytest.fixture
def pet_module(tmp_path: Path) -> Iterator[str]:
    name = "nb_core_pets"
    write_importable_module(tmp_path, name, PET_MODULE_SOURCE)
    added = with_sys_path(tmp_path)
    try:
        yield name
    finally:
        remove_sys_path(added, [name])


@pytest.fixture
def own_module(tmp_path: Path) -> Iterator[str]:
    name = "nb_core_own_orders"
    write_importable_module(tmp_path, name, OWN_ORDER_SOURCE)
    added = with_sys_path(tmp_path)
    try:
        yield name
    finally:
        remove_sys_path(added, [name])


@pytest.fixture
async def books(
    scratch_db: AsyncDatabase[Any], pet_module: str
) -> AsyncIterator[LocalNotebooks]:
    made = LocalNotebooks(
        server_dsn(), scratch_db.name, [pet_module], timeout=30, idle=3600
    )
    yield made
    await made.close()


async def _run(
    book: Notebook, code: str, cell: NotebookCell | None = None
) -> NotebookCell:
    target = cell or book.cells[0]
    book.set_code(target.id, code)
    return await book.run(target.id)


def _text_of(cell: NotebookCell) -> str:
    return "".join(o.get("text", "") for o in cell.outputs)


async def _wait_running(book: Notebook) -> None:
    while book.running is None:
        await asyncio.sleep(0.05)


async def test_a_cell_runs_and_the_last_expression_is_shown(
    books: LocalNotebooks,
) -> None:
    book = books.create("me")
    cell = await _run(book, "x = 20\nx + 22")
    assert cell.status == "ok"
    assert cell.outputs == [{"type": "text", "text": "42"}]


async def test_names_live_on_between_cells(books: LocalNotebooks) -> None:
    book = books.create("me")
    await _run(book, "total = 5")
    second = book.add_cell()
    result = await _run(book, "total * 2", second)
    assert _text_of(result) == "10"


async def test_print_is_shown_in_the_cell_and_not_in_the_protocol(
    books: LocalNotebooks,
) -> None:
    book = books.create("me")
    code = "import sys\nprint('hello')\nprint('oops', file=sys.stderr)\n7"
    cell = await _run(book, code)
    kinds = [(o["type"], o.get("name")) for o in cell.outputs]
    assert ("stream", "stdout") in kinds
    assert ("stream", "stderr") in kinds
    assert cell.outputs[-1] == {"type": "text", "text": "7"}
    assert cell.status == "ok"


async def test_a_write_to_the_real_stdout_does_not_break_the_protocol(
    books: LocalNotebooks,
) -> None:
    book = books.create("me")
    await _run(book, "import os\nos.write(1, b'garbage\\n')")
    cell = await _run(book, "1 + 1", book.add_cell())
    assert _text_of(cell) == "2"


async def test_top_level_await_and_the_models_are_ready(
    books: LocalNotebooks, scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["pets"].insert_one({"name": "Rex", "legs": 4})
    book = books.create("me")
    cell = await _run(book, "pets = await Pet.find().to_list()\npets")
    assert cell.status == "ok", cell.error
    [table] = cell.outputs
    assert table["type"] == "table"
    assert "name" in table["columns"]
    assert book.models == ["Pet"]
    names = await _run(
        book,
        "[n for n in ('db', 'agg', 'chart', 'Pet') if n in globals()]",
        book.add_cell(),
    )
    assert _text_of(names) == "['agg', 'chart', 'Pet']"


async def test_odm_and_raw_queries_work_without_db_in_a_cell(
    books: LocalNotebooks, scratch_db: AsyncDatabase[Any]
) -> None:
    await scratch_db["pets"].insert_many(
        [{"name": "a", "legs": 4}, {"name": "b", "legs": 2}]
    )
    book = books.create("me")
    cell = await _run(book, "len(await Pet.find().raw().to_list())")
    assert _text_of(cell) == "2"
    no_db = await _run(book, "db", book.add_cell())
    assert no_db.status == "error"
    assert no_db.error is not None
    assert no_db.error["name"] == "NameError"


async def test_chart_output_is_checked_data(books: LocalNotebooks) -> None:
    book = books.create("me")
    cell = await _run(book, "chart.bar({'a': 2, 'b': 4}, title='t')")
    [shown] = cell.outputs
    assert shown["type"] == "chart"
    assert shown["kind"] == "bar"
    assert shown["columns"] == {"label": ["a", "b"], "value": [2, 4]}
    assert shown["options"] == {"title": "t"}


async def test_an_error_shows_the_cell_and_the_notebook_goes_on(
    books: LocalNotebooks,
) -> None:
    book = books.create("me")
    await _run(book, "keep = 1")
    result = await _run(book, "1 / 0", book.add_cell())
    assert result.status == "error"
    assert result.error is not None
    assert result.error["name"] == "ZeroDivisionError"
    assert _text_of(await _run(book, "keep", book.add_cell())) == "1"


async def test_a_cell_that_blocks_ends_at_the_timeout(
    scratch_db: AsyncDatabase[Any], pet_module: str
) -> None:
    made = LocalNotebooks(
        server_dsn(), scratch_db.name, [pet_module], timeout=1.5
    )
    try:
        book = made.create("me")
        started = time.monotonic()
        cell = await _run(book, "import time\ntime.sleep(60)")
        assert cell.status == "timeout"
        assert time.monotonic() - started < 20
        assert cell.note is not None
        assert "variables are gone" in cell.note
        assert _text_of(await _run(book, "1 + 1", book.add_cell())) == "2"
    finally:
        await made.close()


async def test_a_cell_that_awaits_forever_can_be_stopped(
    books: LocalNotebooks,
) -> None:
    book = books.create("me")
    await _run(book, "kept = 3")
    slow = book.add_cell()
    book.set_code(slow.id, "import asyncio\nawait asyncio.sleep(60)")
    task = asyncio.create_task(book.run(slow.id))
    await _wait_running(book)
    await asyncio.sleep(0.3)
    await book.stop()
    cell = await task
    assert cell.status == "stopped"
    assert _text_of(await _run(book, "kept", book.add_cell())) == "3"


async def test_a_cell_stuck_in_plain_code_is_ended_by_stop(
    books: LocalNotebooks,
) -> None:
    book = books.create("me")
    stuck = book.cells[0]
    book.set_code(stuck.id, "while True:\n    pass")
    task = asyncio.create_task(book.run(stuck.id))
    await _wait_running(book)
    await asyncio.sleep(0.5)
    await book.stop()
    cell = await asyncio.wait_for(task, 20)
    assert cell.status == "stopped"
    assert cell.note is not None
    assert "ended" in cell.note
    assert _text_of(await _run(book, "2 + 2", book.add_cell())) == "4"


async def test_a_cell_that_kills_the_process_is_reported(
    books: LocalNotebooks,
) -> None:
    book = books.create("me")
    cell = await _run(book, "import os\nos._exit(3)")
    assert cell.status == "died"
    assert cell.note is not None
    assert "ended" in cell.note
    assert _text_of(await _run(book, "1", book.add_cell())) == "1"


async def test_restart_clears_the_names(books: LocalNotebooks) -> None:
    book = books.create("me")
    await _run(book, "gone = 1")
    await book.restart()
    result = await _run(book, "gone", book.add_cell())
    assert result.status == "error"
    assert result.error is not None
    assert result.error["name"] == "NameError"


async def test_only_one_cell_runs_at_a_time(books: LocalNotebooks) -> None:
    book = books.create("me")
    slow = book.cells[0]
    book.set_code(slow.id, "import asyncio\nawait asyncio.sleep(3)")
    task = asyncio.create_task(book.run(slow.id))
    await _wait_running(book)
    with pytest.raises(NotebookBusyError, match="running") as busy:
        await book.run(book.add_cell().id)
    assert busy.value.beanie_hint
    await book.stop()
    await task


async def test_the_process_does_not_inherit_the_environment(
    monkeypatch: Any, books: LocalNotebooks
) -> None:
    monkeypatch.setenv("BEANIE_SECRET", "s" * 40)
    monkeypatch.setenv("SOME_API_TOKEN", "t0ken")
    book = books.create("me")
    cell = await _run(
        book,
        "import os\n"
        "sorted(k for k in os.environ if k.startswith(('BEANIE', 'SOME')))",
    )
    assert _text_of(cell) == "[]"


def test_the_environment_is_small_and_has_the_connection(
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("BEANIE_SECRET", "s" * 40)
    dsn = dsn_with_database("db").replace("://", "://u:p@", 1)
    env = child_env(dsn, "db", ["a.b"])
    assert env["BEANIE_NOTEBOOK_DSN"] == dsn
    assert env["BEANIE_NOTEBOOK_MODELS"] == "a.b"
    assert "BEANIE_SECRET" not in env
    assert "PYTHONPATH" in env


async def test_a_missing_models_module_is_a_message(
    scratch_db: AsyncDatabase[Any],
) -> None:
    made = LocalNotebooks(server_dsn(), scratch_db.name, ["no.such.module"])
    try:
        book = made.create("me")
        cell = await _run(book, "1")
        assert cell.status == "error"
        assert cell.note is not None
        assert "no.such.module" in cell.note
    finally:
        await made.close()


def test_owners_see_only_their_notebooks_and_have_a_limit() -> None:
    made = Notebooks(server_dsn(), None, [])
    book = made.create("ann")
    assert made.find("ann", book.id) is book
    assert made.find("bob", book.id) is None
    assert made.of("bob") == []
    for _ in range(LIMITS.max_notebooks - 1):
        made.create("ann")
    with pytest.raises(NotebookError, match="delete one") as limit_err:
        made.create("ann")
    assert limit_err.value.beanie_code == "notebooks"
    assert limit_err.value.beanie_hint
    made.create("bob")


def test_cells_are_limited_and_the_last_one_stays() -> None:
    made = Notebooks(server_dsn(), None, [])
    book = made.create("me")
    for _ in range(LIMITS.max_cells - 1):
        book.add_cell()
    with pytest.raises(NotebookError, match="at most") as cells_err:
        book.add_cell()
    assert cells_err.value.beanie_hint
    for cell in list(book.cells):
        book.remove_cell(cell.id)
    assert len(book.cells) == 1
    with pytest.raises(NotebookError, match="at most") as size_err:
        book.set_code(book.cells[0].id, "x" * 200_000)
    assert size_err.value.beanie_hint


def test_add_cell_below_a_given_one() -> None:
    made = Notebooks(server_dsn(), None, [])
    book = made.create("me")
    first = book.cells[0]
    last = book.add_cell()
    middle = book.add_cell(after=first.id)
    assert [c.id for c in book.cells] == [first.id, middle.id, last.id]


def test_what_the_process_says_is_cut_to_known_shapes() -> None:
    nan = float("nan")
    raw: list[Any] = [
        {"type": "text", "text": "ok", "html": "<script>"},
        {"type": "evil", "text": "x"},
        {
            "type": "chart",
            "kind": "bar",
            "x": "label",
            "y": "value",
            "columns": {"label": ["a"], "value": [nan]},
        },
        {
            "type": "chart",
            "kind": "pie",
            "x": "label",
            "y": "value",
            "columns": {"label": ["a"], "value": [1]},
        },
        {
            "type": "table",
            "columns": ["a"],
            "rows": [[{"text": "1", "kind": "int"}]],
        },
        {"type": "table", "columns": ["a"], "rows": ["not a row"]},
        "string",
    ]
    kept = clean_outputs(raw, LIMITS)
    # the chart of a lone NaN is refused by the engine: its reason is shown
    assert [k["type"] for k in kept] == ["text", "text", "table"]
    assert "no numbers to draw" in kept[1]["text"]
    assert "html" not in kept[0]
    assert clean_outputs("nonsense", LIMITS) == []


async def test_the_notebook_exports_to_ipynb(books: LocalNotebooks) -> None:
    book = books.create("me")
    await _run(book, "print('hi')\n[{'a': '<b>'}]")
    await _run(book, "1 / 0", book.add_cell())
    nb = to_ipynb(book)
    assert nb["nbformat"] == 4
    code = [c for c in nb["cells"] if c["cell_type"] == "code"][1:]
    assert code[0]["source"] == ["print('hi')\n", "[{'a': '<b>'}]"]
    kinds = [o["output_type"] for o in code[0]["outputs"]]
    assert kinds == ["stream", "execute_result"]
    data = code[0]["outputs"][1]["data"]
    assert "application/vnd.beanie.table+json" in data
    assert "text/html" not in data
    assert code[1]["outputs"][-1]["output_type"] == "error"
    assert nb["cells"][0]["cell_type"] == "markdown"


async def test_idle_notebooks_lose_their_process_but_keep_their_cells(
    scratch_db: AsyncDatabase[Any], pet_module: str
) -> None:
    made = LocalNotebooks(
        server_dsn(), scratch_db.name, [pet_module], idle=0.2
    )
    try:
        book = made.create("me")
        await _run(book, "1")
        assert book.started
        await asyncio.sleep(0.4)
        await made.reap()
        assert not book.started
        assert book.cells[0].code == "1"
    finally:
        await made.close()


def test_a_table_with_a_cell_that_is_not_a_cell_is_dropped() -> None:
    good = {"text": "1", "kind": "int"}
    kept = clean_outputs(
        [
            {"type": "table", "columns": ["a", "b"], "rows": [[good, "bad"]]},
            {"type": "table", "columns": ["a"], "rows": [[good]]},
        ],
        LIMITS,
    )
    assert len(kept) == 1
    assert kept[0]["rows"][0][0] == {"kind": "int", "text": "1", "full": ""}


@pytest.mark.parametrize(
    "chart",
    [
        {"kind": "bar", "labels": "ab", "values": [1, 2]},  # labels not a list
        {
            "kind": "bar",
            "labels": ["a", "b"],
            "values": "12",
        },  # no values list
        {"kind": "bar", "labels": ["a"], "values": [1, 2]},  # too few labels
    ],
)
def test_a_chart_that_is_not_checked_data_is_dropped(
    chart: dict[str, Any],
) -> None:
    assert clean_outputs([{"type": "chart", **chart}], LIMITS) == []


@pytest.mark.parametrize(
    "chart, reason",
    [
        (
            {
                "kind": "bar",
                "x": "label",
                "y": "value",
                "columns": {"label": [], "value": []},
            },
            "no numbers to draw",
        ),
        (
            {
                "kind": "bar",
                "x": "label",
                "y": "value",
                "columns": {"label": ["a"], "value": [True]},
            },
            "a chart needs numbers",
        ),
        (
            {
                "kind": "line",
                "x": "label",
                "y": "value",
                "columns": {"label": ["a"], "value": [float("inf")]},
            },
            "an infinity",
        ),
    ],
)
def test_a_chart_the_engine_refuses_becomes_its_reason_as_text(
    chart: dict[str, Any], reason: str
) -> None:
    [shown] = clean_outputs([{"type": "chart", **chart}], LIMITS)
    assert shown["type"] == "text"
    assert shown["text"].startswith("The chart cannot be drawn: ")
    assert reason in shown["text"]


def test_a_chart_keeps_what_is_checked_and_drops_none_options() -> None:
    [shown] = clean_outputs(
        [
            {
                "type": "chart",
                "kind": "line",
                "x": "label",
                "y": "value",
                "columns": {"label": ["a", "b"], "value": [1, 2.5]},
                "options": {"title": "Trend", "subtitle": None},
            }
        ],
        LIMITS,
    )
    assert shown["type"] == "chart"
    assert shown["kind"] == "line"
    assert shown["options"] == {"title": "Trend"}
    assert shown["columns"] == {"label": ["a", "b"], "value": [1, 2.5]}


def test_a_cell_cannot_be_added_after_one_that_does_not_exist_it_goes_last() -> (
    None
):
    made = Notebooks(server_dsn(), None, [])
    book = made.create("me")
    first = book.cells[0]
    added = book.add_cell(after="no-such-cell")
    assert [c.id for c in book.cells] == [first.id, added.id]


def test_removing_a_cell_that_does_not_exist_changes_nothing() -> None:
    made = Notebooks(server_dsn(), None, [])
    book = made.create("me")
    book.remove_cell("no-such-cell")
    assert len(book.cells) == 1


def test_a_cell_that_does_not_exist_cannot_be_written_or_run() -> None:
    made = Notebooks(server_dsn(), None, [])
    book = made.create("me")
    with pytest.raises(CellNotFoundError, match="no such cell") as missing:
        book.set_code("no-such-cell", "1")
    assert missing.value.beanie_hint


async def test_a_cell_that_does_not_exist_or_is_text_is_not_run() -> None:
    made = Notebooks(server_dsn(), None, [])
    book = made.create("me")
    with pytest.raises(CellNotFoundError, match="no such cell") as missing:
        await book.run("no-such-cell")
    assert missing.value.beanie_hint
    book.cells[0].kind = "text"
    with pytest.raises(NotebookError, match="written, not run") as text_err:
        await book.run(book.cells[0].id)
    assert text_err.value.beanie_hint


async def test_a_running_cell_cannot_be_removed(books: LocalNotebooks) -> None:
    book = books.create("me")
    slow = book.cells[0]
    book.set_code(slow.id, "import asyncio\nawait asyncio.sleep(3)")
    task = asyncio.create_task(book.run(slow.id))
    await _wait_running(book)
    with pytest.raises(NotebookBusyError, match="stop it first") as busy:
        book.remove_cell(slow.id)
    assert busy.value.beanie_hint
    await book.stop()
    await task


def test_the_export_writes_text_chart_and_unknown_outputs() -> None:
    made = Notebooks(server_dsn(), None, [])
    book = made.create("me")
    book.cells[0].outputs = [
        {"type": "text", "text": "42"},
        {
            "type": "chart",
            "kind": "bar",
            "x": "label",
            "y": "value",
            "columns": {"label": ["a", "b"], "value": [1.0, 2.5]},
            "options": {"title": "t"},
        },
        {"type": "mystery"},
    ]
    book.cells[0].kind = "code"
    code = [c for c in to_ipynb(book)["cells"] if c["cell_type"] == "code"][1]
    outputs = code["outputs"]
    assert len(outputs) == 2
    assert outputs[0]["data"] == {"text/plain": ["42"]}
    plain = "".join(outputs[1]["data"]["text/plain"])
    assert plain.startswith("[bar chart] t\n")
    assert "a: 1" in plain
    assert "b: 2.5" in plain


async def test_what_the_local_process_shows_never_holds_the_login() -> None:
    secret_uri = dsn_with_database("shop").replace(
        "://", "://reader:s3cretpw@", 1
    )

    class EchoProcess(notebooks.NotebookProcess):
        async def send(self, message: dict[str, Any]) -> None:
            await asyncio.sleep(0)
            self._inbox.put_nowait(
                {
                    "type": "done",
                    "id": message["id"],
                    "status": "error",
                    "outputs": [
                        {"type": "text", "text": f"client for {secret_uri}"},
                        {
                            "type": "stream",
                            "name": "stdout",
                            "text": "pw=s3cretpw",
                        },
                    ],
                    "error": {
                        "name": "Boom",
                        "message": f"cannot use {secret_uri}",
                        "trace": "password s3cretpw",
                    },
                }
            )

    process = EchoProcess(secret_uri, None, [], login_check=fine_login)
    result = await process.run("c1", "x", 5)
    shown = json.dumps([result.outputs, result.error, result.note])
    assert "s3cretpw" not in shown
    assert "[login hidden]" in shown


async def test_a_login_the_server_does_not_accept_stops_the_start() -> None:
    secret_uri = dsn_with_database("shop").replace(
        "://", "://reader:s3cretpw@", 1
    )

    async def bad(uri: str) -> str:
        await asyncio.sleep(0)
        return f"may change data, for {uri}"

    process = notebooks.NotebookProcess(secret_uri, None, [], login_check=bad)
    with pytest.raises(NotebookError) as raised:
        await process.start()
    assert raised.value.beanie_code == "login"
    assert raised.value.beanie_hint
    assert "s3cretpw" not in str(raised.value)
    assert not process.alive


def test_the_kind_of_a_table_cell_is_one_of_the_known_words() -> None:
    for good in (
        "int",
        "dec",
        "id",
        "string",
        "date",
        "bool",
        "null",
        "neutral",
    ):
        assert clean_cell({"kind": good, "text": "1"}, LIMITS)["kind"] == good
    for bad in ("number", 'x" onmouseover="alert(1)', "cell-x", "a b", "<b>"):
        assert (
            clean_cell({"kind": bad, "text": "1"}, LIMITS)["kind"] == "neutral"
        )


async def test_the_local_kind_gives_the_cell_the_real_classes_with_custom_types(
    scratch_db: AsyncDatabase[Any], own_module: str
) -> None:
    process = notebooks.NotebookProcess(
        server_dsn(), scratch_db.name, [own_module], login_check=fine_login
    )
    await process.start()
    try:
        result = await process.run(
            "c1",
            "print(OwnOrder.__module__, hasattr(OwnOrder, 'shout'))",
            30,
        )
    finally:
        await process.kill()
    text = json.dumps(result.outputs)
    assert result.status == "ok"
    assert f"{own_module} True" in text


async def test_a_write_from_a_cell_in_the_local_kind_runs_the_hook(
    scratch_db: AsyncDatabase[Any], own_module: str
) -> None:
    process = notebooks.NotebookProcess(
        server_dsn(), scratch_db.name, [own_module], login_check=fine_login
    )
    await process.start()
    try:
        result = await process.run(
            "c1",
            "from decimal import Decimal\n"
            "order = OwnOrder(total=Decimal('2'))\n"
            "await order.insert()\n"
            "print(order.note)",
            30,
        )
    finally:
        await process.kill()
    assert result.status == "ok"
    assert "stamped" in json.dumps(result.outputs)
    stored = await scratch_db["own_orders"].find_one({})
    assert stored is not None
    assert stored["note"] == "stamped"


async def test_notebook_process_times_out_when_runner_does_not_start_in_time(
    tmp_path: Path,
) -> None:
    name = "nb_slow_start_runner"
    write_importable_module(tmp_path, name, "import time\ntime.sleep(10)\n")
    added = with_sys_path(tmp_path)
    try:
        process = NotebookProcess(
            server_dsn(),
            None,
            [],
            login_check=fine_login,
            runner=name,
            start_seconds=0.15,
        )
        with pytest.raises(NotebookError) as raised:
            await process.start()
        assert "did not start in time" in str(raised.value)
        assert raised.value.beanie_hint is not None
        assert "open the notebook again" in raised.value.beanie_hint.lower()
        assert "runner" in raised.value.beanie_hint.lower()
        assert not process.alive
    finally:
        remove_sys_path(added, [name])


async def test_notebook_process_refuses_an_oversized_runner_line(
    tmp_path: Path,
) -> None:
    name = "nb_oversized_line_runner"
    write_importable_module(
        tmp_path,
        name,
        "import json, sys, time\n"
        "sys.stdout.write(json.dumps({'type': 'ready', 'models': ['x' * 400]}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(10)\n",
    )
    added = with_sys_path(tmp_path)
    try:
        accepted = NotebookProcess(
            server_dsn(),
            None,
            [],
            login_check=fine_login,
            runner=name,
            max_line=1024,
        )
        try:
            await accepted.start()
            assert accepted.alive is True
            assert accepted.models == ["x" * 400]
        finally:
            await accepted.kill()

        refused = NotebookProcess(
            server_dsn(),
            None,
            [],
            login_check=fine_login,
            runner=name,
            max_line=64,
        )
        with pytest.raises(NotebookError) as raised:
            await refused.start()
        assert "could not start" in str(raised.value)
        assert raised.value.beanie_hint is not None
        assert "log" in raised.value.beanie_hint.lower()
        assert "open the notebook again" in raised.value.beanie_hint.lower()
        assert not refused.alive
    finally:
        remove_sys_path(added, [name])


async def test_notebooks_forwards_login_check_to_new_processes(
    scratch_db: AsyncDatabase[Any], pet_module: str
) -> None:
    async def reject_login(uri: str) -> str:
        await asyncio.sleep(0)
        return "rejected by login check"

    rejected = Notebooks(
        server_dsn(),
        scratch_db.name,
        [pet_module],
        login_check=reject_login,
    )
    try:
        book = rejected.create("me")
        cell = await _run(book, "1 + 1")
        assert cell.status == "error"
        assert cell.note is not None
        assert "rejected by login check" in cell.note
        assert "connection string" in cell.note.lower()
        assert cell.outputs == []
    finally:
        await rejected.close()

    allowed = Notebooks(
        server_dsn(),
        scratch_db.name,
        [pet_module],
        timeout=30,
        idle=3600,
        login_check=fine_login,
    )
    try:
        book = allowed.create("me")
        cell = await _run(book, "20 + 22")
        assert cell.status == "ok"
        assert cell.outputs == [{"type": "text", "text": "42"}]
    finally:
        await allowed.close()


async def test_local_notebook_scrubs_credentials_before_truncation(
    scratch_db: AsyncDatabase[Any],
) -> None:
    secret = "SuperSecretPass99"
    auth_dsn = server_dsn().replace("://", f"://reader:{secret}@", 1)
    limits = NotebookLimits(max_text=50, max_stream=50)
    shelf = LocalNotebooks(
        auth_dsn,
        scratch_db.name,
        [],
        timeout=30,
        idle=3600,
        limits=limits,
    )
    try:
        book = shelf.create("me")
        # Password straddles the 50-char truncation boundary in both text (53 vs 50)
        # and stream (52 vs 49) outputs, while scrubbed outputs fit within 50 chars.
        text_cell = await _run(book, f"'a' * 34 + {secret!r}")
        assert text_cell.status == "ok", text_cell.error
        text_out = _text_of(text_cell)
        assert "[login hidden]" in text_out
        assert secret not in text_out
        assert "SuperS" not in text_out

        stream_cell = await _run(
            book, f"print('a' * 34 + {secret!r})", book.add_cell()
        )
        assert stream_cell.status == "ok", stream_cell.error
        stream_out = _text_of(stream_cell)
        assert "[login hidden]" in stream_out
        assert secret not in stream_out
        assert "SuperS" not in stream_out

        # Non-secret long output is still truncated at max_text=50.
        plain_cell = await _run(book, "'b' * 80", book.add_cell())
        assert plain_cell.status == "ok", plain_cell.error
        plain_out = _text_of(plain_cell)
        assert "[text shown 50 of" in plain_out

        exported_outputs = json.dumps(
            [c.get("outputs", []) for c in to_ipynb(book)["cells"]]
        )
        assert "[login hidden]" in exported_outputs
        assert secret not in exported_outputs
        assert "SuperS" not in exported_outputs
    finally:
        await shelf.close()
