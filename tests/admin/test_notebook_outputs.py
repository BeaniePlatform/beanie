"""Feature tests for notebook output storage policy, taint propagation, unreadable hiding, and retention expiry."""

from __future__ import annotations

import asyncio
import json
import random
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import NotebookError
from beanie.notebook._limits import NotebookLimits
from beanie.platform.admin._notebook_outputs import OutputPolicy
from beanie.platform.admin._notebook_store import (
    CollectionStore,
    FileStore,
    NotebookStore,
    StoredNotebook,
    StoredSummary,
)
from beanie.platform.admin._notebooks import (
    Notebook,
    NotebookCell,
    Notebooks,
    Result,
)
from tests.support.database import server_dsn

pytestmark = pytest.mark.feature

SENSITIVE = {"orders": False, "customers": True}
DAY = 86400.0


def _policy(allow: bool = False) -> OutputPolicy:
    return OutputPolicy(
        sensitive=lambda name: SENSITIVE.get(name, True), store_sensitive=allow
    )


class ScriptedProcess:
    """Process returning scripted cell results for output policy tests."""

    models: list[str] = []

    def __init__(self, reads_known: bool, answers: dict[str, Result]) -> None:
        self.reads_known = reads_known
        self.answers = answers
        self.alive = False

    async def start(self) -> None:
        await asyncio.sleep(0)
        self.alive = True

    async def run(self, cell_id: str, code: str, timeout: float) -> Result:
        await asyncio.sleep(0)
        return self.answers[code]

    async def send(self, message: dict[str, Any]) -> None:
        await asyncio.sleep(0)

    async def kill(self) -> None:
        await asyncio.sleep(0)
        self.alive = False


def _result(reads: tuple[str, ...] = (), text: str = "42") -> Result:
    return Result("ok", [{"type": "text", "text": text}], None, None, reads)


class ScriptedNotebooks(Notebooks):
    def __init__(
        self,
        store: NotebookStore,
        answers: dict[str, Result],
        *,
        reads_known: bool = True,
        **kw: Any,
    ) -> None:
        super().__init__(server_dsn(), "db", [], store=store, **kw)
        self.answers = answers
        self.reads_known = reads_known

    def _new_process(self, owner: str) -> ScriptedProcess:
        return ScriptedProcess(self.reads_known, self.answers)


@pytest.fixture(params=["collection", "files"])
def store(
    request: pytest.FixtureRequest,
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> NotebookStore:
    if request.param == "collection":
        return CollectionStore(scratch_db["_beanie_admin_notebooks"])
    return FileStore(tmp_path / "books")


async def _run_cell(
    panel: ScriptedNotebooks, code: str = "x", title: str = "A"
) -> tuple[Notebook, NotebookCell]:
    book = panel.create("ana", title)
    book.set_code(book.cells[0].id, code)
    cell = await book.run(book.cells[0].id)
    await panel.save(book)
    return book, cell


def _outputs_in(stored: StoredNotebook | None) -> str:
    assert stored is not None
    return json.dumps(stored.ipynb["cells"][0]["outputs"])


async def test_the_result_of_a_cell_that_read_a_plain_collection_is_stored(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store, {"x": _result(("orders",), "paid: 12")}, policy=_policy()
    )
    book, cell = await _run_cell(panel)
    assert cell.unsaved is None
    stored = await store.load("ana", book.id)
    assert "paid: 12" in _outputs_in(stored)
    again = ScriptedNotebooks(store, {}, policy=_policy())
    await again.load_owner("ana")
    (back,) = again.of("ana")
    assert back.cells[0].outputs == [{"type": "text", "text": "paid: 12"}]
    assert back.cells[0].status == "ok"
    assert back.cells[0].reads == ("orders",)


async def test_a_cell_that_read_nothing_is_stored(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(store, {"x": _result((), "2")}, policy=_policy())
    book, cell = await _run_cell(panel)
    assert "2" in _outputs_in(await store.load("ana", book.id))
    assert cell.unsaved is None


@pytest.mark.parametrize("collection", ["customers", "mystery"])
async def test_a_sensitive_or_unknown_collection_keeps_the_result_out(
    store: NotebookStore, collection: str
) -> None:
    panel = ScriptedNotebooks(
        store,
        {"x": _result(("orders", collection), "ana@example.com")},
        policy=_policy(),
    )
    book, cell = await _run_cell(panel)
    assert cell.unsaved is not None
    assert collection in cell.unsaved
    assert "store_sensitive_outputs" in cell.unsaved
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "ana@example.com" not in json.dumps(stored.ipynb)
    assert "".join(stored.ipynb["cells"][0]["source"]) == "x"
    assert book.cells[0].outputs


async def test_the_admin_can_allow_sensitive_results(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store,
        {"x": _result(("customers",), "ana@example.com")},
        policy=_policy(True),
    )
    book, cell = await _run_cell(panel)
    assert cell.unsaved is None
    assert "ana@example.com" in _outputs_in(await store.load("ana", book.id))


async def test_a_notebook_can_be_set_not_to_store_results(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store, {"x": _result(("orders",), "paid: 12")}, policy=_policy()
    )
    book = panel.create("ana", "A")
    book.keep_output = False
    book.set_code(book.cells[0].id, "x")
    cell = await book.run(book.cells[0].id)
    await panel.save(book)
    assert cell.unsaved is not None
    assert "not to save results" in cell.unsaved
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "paid: 12" not in json.dumps(stored.ipynb)
    again = ScriptedNotebooks(store, {}, policy=_policy())
    await again.load_owner("ana")
    assert again.of("ana")[0].keep_output is False


async def test_the_result_of_an_old_run_is_removed_when_the_new_run_may_not_be_stored(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store,
        {
            "x": _result(("orders",), "old: 1"),
            "y": _result(("customers",), "new: ana"),
        },
        policy=_policy(),
    )
    book, _ = await _run_cell(panel)
    assert "old: 1" in _outputs_in(await store.load("ana", book.id))
    book.set_code(book.cells[0].id, "y")
    await book.run(book.cells[0].id)
    await panel.save(book)
    stored = await store.load("ana", book.id)
    assert stored is not None
    text = json.dumps(stored.ipynb)
    assert "old: 1" not in text
    assert "new: ana" not in text


async def test_an_error_is_a_result_too(store: NotebookStore) -> None:
    failed = Result(
        "error",
        [],
        {"name": "KeyError", "message": "ana@example.com", "trace": "tb"},
        None,
        ("customers",),
    )
    panel = ScriptedNotebooks(store, {"x": failed}, policy=_policy())
    book, cell = await _run_cell(panel)
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "ana@example.com" not in json.dumps(stored.ipynb)
    assert cell.unsaved is not None
    assert "customers" in cell.unsaved
    assert "store_sensitive_outputs" in cell.unsaved


async def test_a_process_that_cannot_tell_what_was_read_stores_nothing_by_default(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store,
        {"x": _result((), "paid: 12")},
        reads_known=False,
        policy=_policy(),
    )
    book, cell = await _run_cell(panel)
    assert cell.unsaved is not None
    assert "does not tell" in cell.unsaved
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "paid: 12" not in json.dumps(stored.ipynb)
    open_panel = ScriptedNotebooks(
        store,
        {"x": _result((), "paid: 12")},
        reads_known=False,
        policy=_policy(True),
    )
    other, cell2 = await _run_cell(open_panel, title="B")
    assert cell2.unsaved is None
    assert "paid: 12" in _outputs_in(await store.load("ana", other.id))


async def test_without_a_policy_no_result_is_stored(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(store, {"x": _result((), "paid: 12")})
    book, _ = await _run_cell(panel)
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "paid: 12" not in json.dumps(stored.ipynb)


async def test_a_result_that_does_not_fit_is_not_stored_and_the_code_is(
    store: NotebookStore,
) -> None:
    noise = random.Random(3)
    big = "".join(chr(33 + noise.randrange(90)) for _ in range(30_000))
    limits = NotebookLimits(max_file_compressed=4_000, max_text=200_000)
    panel = ScriptedNotebooks(
        store,
        {"x": _result(("orders",), "small"), "y": _result(("orders",), big)},
        policy=_policy(),
        limits=limits,
    )
    book, first = await _run_cell(panel)
    assert first.unsaved is None
    second = book.add_cell(None, "code")
    book.set_code(second.id, "y")
    cell = await book.run(second.id)
    await panel.save(book)
    assert cell.unsaved is not None
    assert "limit" in cell.unsaved
    assert "max_file_compressed" in cell.unsaved
    stored = await store.load("ana", book.id)
    assert stored is not None
    text = json.dumps(stored.ipynb)
    assert big[:50] not in text
    assert "small" in text
    assert ["".join(c["source"]) for c in stored.ipynb["cells"]] == ["x", "y"]


async def test_the_switch_and_the_marks_reach_the_stored_file_only_as_metadata(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store, {"x": _result(("orders",), "paid: 12")}, policy=_policy()
    )
    book, _ = await _run_cell(panel)
    stored = await store.load("ana", book.id)
    assert stored is not None
    cell_meta = stored.ipynb["cells"][0]["metadata"]["beanie"]
    assert cell_meta["reads"] == ["orders"]
    assert cell_meta["status"] == "ok"
    assert stored.ipynb["metadata"]["beanie"]["keep_output"] is True


async def test_data_that_a_variable_carries_to_a_later_cell_is_not_stored(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store,
        {
            "df = customers": _result(("customers",), "42 rows"),
            "print(df)": _result((), "ana@example.com"),
        },
        policy=_policy(),
    )
    book = panel.create("ana", "A")
    first = book.cells[0]
    book.set_code(first.id, "df = customers")
    await book.run(first.id)
    second = book.add_cell(None, "code")
    book.set_code(second.id, "print(df)")
    cell = await book.run(second.id)
    await panel.save(book)
    assert cell.unsaved is not None
    assert "customers" in cell.unsaved
    stored = await store.load("ana", book.id)
    assert stored is not None
    text = json.dumps(stored.ipynb)
    assert "ana@example.com" not in text
    assert "42 rows" not in text
    assert cell.reads == ("customers",)


async def test_a_restart_of_the_kernel_clears_what_it_had_read(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store,
        {
            "df = customers": _result(("customers",), "42 rows"),
            "1 + 1": _result((), "2"),
        },
        policy=_policy(),
    )
    book = panel.create("ana", "A")
    first = book.cells[0]
    book.set_code(first.id, "df = customers")
    await book.run(first.id)
    await book.restart()
    second = book.add_cell(None, "code")
    book.set_code(second.id, "1 + 1")
    cell = await book.run(second.id)
    await panel.save(book)
    assert cell.unsaved is None
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "2" in json.dumps(stored.ipynb)


@pytest.mark.parametrize("status", ["timeout", "died", "stopped"])
async def test_a_cell_that_did_not_report_what_it_read_is_stored_as_unknown(
    store: NotebookStore, status: str
) -> None:
    ended = Result(
        status, [{"type": "text", "text": "partial data"}], None, None, ()
    )
    panel = ScriptedNotebooks(store, {"x": ended}, policy=_policy())
    book, cell = await _run_cell(panel)
    assert cell.unsaved is not None
    assert "did not report" in cell.unsaved
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "partial data" not in json.dumps(stored.ipynb)


async def test_a_dropped_result_still_says_why_after_a_restart(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store,
        {"x": _result(("customers",), "ana@example.com")},
        policy=_policy(),
    )
    _book, cell = await _run_cell(panel)
    why = cell.unsaved
    again = ScriptedNotebooks(store, {}, policy=_policy())
    await again.load_owner("ana")
    (back,) = again.of("ana")
    assert back.cells[0].outputs == []
    assert back.cells[0].unsaved == why
    await again.save(back)
    third = ScriptedNotebooks(store, {}, policy=_policy())
    await third.load_owner("ana")
    assert third.of("ana")[0].cells[0].unsaved == why


async def test_a_stop_that_leaves_the_kernel_alive_makes_later_cells_unknown(
    store: NotebookStore,
) -> None:
    stopped = Result("stopped", [], None, None, ())
    panel = ScriptedNotebooks(
        store,
        {
            "df = customers": _result(("customers",), "42 rows"),
            "slow()": stopped,
            "print(df)": _result((), "ana@example.com"),
        },
        policy=_policy(),
    )
    book = panel.create("ana", "A")
    ids = [book.cells[0].id]
    for _ in range(2):
        ids.append(book.add_cell(None, "code").id)
    cell = book.cells[0]
    for cell_id, code in zip(
        ids, ["df = customers", "slow()", "print(df)"], strict=True
    ):
        book.set_code(cell_id, code)
        cell = await book.run(cell_id)
    await panel.save(book)
    assert cell.reads_known is False
    assert cell.unsaved is not None
    assert "did not report" in cell.unsaved
    stored = await store.load("ana", book.id)
    assert stored is not None
    assert "ana@example.com" not in json.dumps(stored.ipynb)


async def _stored_book(
    store: NotebookStore,
) -> tuple[ScriptedNotebooks, Notebook, str]:
    panel = ScriptedNotebooks(
        store, {"x": _result(("orders",), "paid: 12")}, policy=_policy()
    )
    book, _cell = await _run_cell(panel)
    again = ScriptedNotebooks(store, {}, policy=_policy())
    await again.load_owner("ana")
    return again, again.of("ana")[0], book.id


async def test_a_result_of_a_collection_the_role_cannot_read_is_hidden(
    store: NotebookStore,
) -> None:
    panel, book, _id = await _stored_book(store)
    panel.hide_unreadable(book, lambda name: name != "orders")
    cell = book.cells[0]
    assert cell.hidden is not None
    assert "orders" in cell.hidden
    assert "run the cell again" in cell.hidden
    assert "paid: 12" not in json.dumps(book.export())


async def test_a_result_the_role_can_read_is_shown(
    store: NotebookStore,
) -> None:
    panel, book, _id = await _stored_book(store)
    panel.hide_unreadable(book, lambda name: True)
    assert book.cells[0].hidden is None
    assert "paid: 12" in json.dumps(book.export())


async def test_a_hidden_result_is_not_deleted_from_the_store(
    store: NotebookStore,
) -> None:
    panel, book, book_id = await _stored_book(store)
    panel.hide_unreadable(book, lambda name: False)
    await panel.save(book)
    assert "paid: 12" in _outputs_in(await store.load("ana", book_id))


async def test_the_role_that_gets_the_right_back_sees_the_result_again(
    store: NotebookStore,
) -> None:
    panel, book, _id = await _stored_book(store)
    panel.hide_unreadable(book, lambda name: False)
    panel.hide_unreadable(book, lambda name: True)
    assert book.cells[0].hidden is None


async def test_running_the_cell_again_clears_the_hiding(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store, {"x": _result(("orders",), "paid: 13")}, policy=_policy()
    )
    book, _cell = await _run_cell(panel)
    panel.hide_unreadable(book, lambda name: False)
    assert book.cells[0].hidden
    cell = await book.run(book.cells[0].id)
    assert cell.hidden is None


class ManualClock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


async def _book_stored_at_day_zero(
    store: NotebookStore, clock: ManualClock, days: int | None
) -> str:
    panel = ScriptedNotebooks(
        store,
        {"x": _result(("orders",), "paid: 12")},
        policy=_policy(),
        retention_days=days,
        clock=clock,
    )
    book, _cell = await _run_cell(panel)
    return book.id


async def _open_at(
    store: NotebookStore,
    clock: ManualClock,
    days: int | None,
    day: int,
    answers: dict[str, Result] | None = None,
) -> tuple[ScriptedNotebooks, Notebook]:
    clock.now = 1_000_000.0 + day * DAY
    panel = ScriptedNotebooks(
        store,
        answers or {},
        policy=_policy(),
        retention_days=days,
        clock=clock,
    )
    await panel.load_owner("ana")
    return panel, panel.of("ana")[0]


async def test_a_result_older_than_the_retention_is_removed_and_says_so(
    store: NotebookStore,
) -> None:
    clock = ManualClock()
    book_id = await _book_stored_at_day_zero(store, clock, 30)
    _panel, book = await _open_at(store, clock, 30, 31)
    cell = book.cells[0]
    assert cell.outputs == []
    assert cell.unsaved is not None
    assert "30 days" in cell.unsaved
    assert "output_retention_days" in cell.unsaved
    assert "paid: 12" not in _outputs_in(await store.load("ana", book_id))


async def test_a_result_inside_the_retention_stays(
    store: NotebookStore,
) -> None:
    clock = ManualClock()
    book_id = await _book_stored_at_day_zero(store, clock, 30)
    _panel, book = await _open_at(store, clock, 30, 29)
    assert book.cells[0].outputs
    assert book.cells[0].unsaved is None
    assert "paid: 12" in _outputs_in(await store.load("ana", book_id))


async def test_without_a_retention_a_result_stays_for_ever(
    store: NotebookStore,
) -> None:
    clock = ManualClock()
    await _book_stored_at_day_zero(store, clock, None)
    _panel, book = await _open_at(store, clock, None, 5000)
    assert book.cells[0].outputs


async def test_saving_again_does_not_renew_the_age_of_a_result(
    store: NotebookStore,
) -> None:
    clock = ManualClock()
    await _book_stored_at_day_zero(store, clock, 30)
    panel, book = await _open_at(store, clock, 30, 20)
    book.title = "B"
    await panel.save(book)
    _panel, later = await _open_at(store, clock, 30, 31)
    assert later.cells[0].outputs == []


async def test_a_run_again_gets_a_new_age(store: NotebookStore) -> None:
    clock = ManualClock()
    await _book_stored_at_day_zero(store, clock, 30)
    panel, book = await _open_at(
        store, clock, 30, 20, {"x": _result(("orders",), "paid: 13")}
    )
    await book.run(book.cells[0].id)
    await panel.save(book)
    _panel, later = await _open_at(store, clock, 30, 40)
    assert later.cells[0].outputs


async def test_a_book_the_panel_already_holds_is_expired_too(
    store: NotebookStore,
) -> None:
    clock = ManualClock()
    book_id = await _book_stored_at_day_zero(store, clock, 1)
    panel, book = await _open_at(store, clock, 1, 0)
    assert book.cells[0].outputs
    clock.now += 3 * DAY
    await panel.load_owner("ana")
    assert book.cells[0].outputs == []
    assert book.cells[0].unsaved is not None
    assert "output_retention_days" in book.cells[0].unsaved
    assert "paid: 12" not in _outputs_in(await store.load("ana", book_id))


async def _forge(store: NotebookStore, book_id: str, value: Any) -> None:
    stored = await store.load("ana", book_id)
    assert stored is not None
    meta = stored.ipynb["cells"][0]["metadata"]["beanie"]
    meta["saved_at"] = value
    await store.save(
        "ana", book_id, stored.title, stored.ipynb, revision=stored.revision
    )


@pytest.mark.parametrize(
    "forged", [float("nan"), float("inf"), 10**400, 1e300, "x", True, None]
)
async def test_an_age_that_cannot_be_trusted_never_stops_the_expiry(
    store: NotebookStore, forged: Any
) -> None:
    clock = ManualClock()
    book_id = await _book_stored_at_day_zero(store, clock, 30)
    await _forge(store, book_id, forged)
    _panel, book = await _open_at(store, clock, 30, 1)
    assert book.cells[0].outputs
    _panel, later = await _open_at(store, clock, 30, 40)
    assert later.cells[0].outputs == []


async def test_an_age_in_the_future_counts_from_now(
    store: NotebookStore,
) -> None:
    clock = ManualClock()
    book_id = await _book_stored_at_day_zero(store, clock, 30)
    await _forge(store, book_id, clock.now + 1000 * DAY)
    _panel, book = await _open_at(store, clock, 30, 1)
    assert book.cells[0].outputs
    _panel, later = await _open_at(store, clock, 30, 40)
    assert later.cells[0].outputs == []


async def test_a_result_with_no_age_gets_one_in_the_file(
    store: NotebookStore,
) -> None:
    clock = ManualClock()
    book_id = await _book_stored_at_day_zero(store, clock, None)
    stored = await store.load("ana", book_id)
    assert stored is not None
    stored.ipynb["cells"][0]["metadata"]["beanie"].pop("saved_at", None)
    await store.save(
        "ana", book_id, stored.title, stored.ipynb, revision=stored.revision
    )
    await _open_at(store, clock, 30, 0)
    again = await store.load("ana", book_id)
    assert again is not None
    assert again.ipynb["cells"][0]["metadata"]["beanie"]["saved_at"] == (
        clock.now
    )


async def test_a_result_just_made_is_not_hidden_before_it_is_stored(
    store: NotebookStore,
) -> None:
    panel = ScriptedNotebooks(
        store, {"x": _result(("orders",), "paid: 14")}, policy=_policy()
    )
    book = panel.create("ana", "A")
    book.set_code(book.cells[0].id, "x")
    cell = await book.run(book.cells[0].id)
    panel.hide_unreadable(book, lambda name: False)
    assert cell.hidden is None


class FlakySaveStore:
    """Store wrapper that fails a configured number of save calls with NotebookError, then delegates."""

    def __init__(self, inner: NotebookStore) -> None:
        self._inner = inner
        self.failures_remaining = 0
        self.save_calls = 0
        self.save_failures = 0

    def with_limits(self, limits: NotebookLimits) -> FlakySaveStore:
        self._inner = self._inner.with_limits(limits)
        return self

    async def list_of(self, owner: str | None) -> list[StoredSummary]:
        return await self._inner.list_of(owner)

    async def load(
        self, owner: str | None, notebook_id: str
    ) -> StoredNotebook | None:
        return await self._inner.load(owner, notebook_id)

    async def save(
        self,
        owner: str | None,
        notebook_id: str,
        title: str,
        ipynb: dict[str, Any],
        *,
        revision: int | None,
    ) -> StoredNotebook:
        self.save_calls += 1
        if self.failures_remaining > 0:
            self.failures_remaining -= 1
            self.save_failures += 1
            raise NotebookError(
                "transient write failure during expiry",
                "write",
                hint="Try saving the notebook again.",
            )
        return await self._inner.save(
            owner, notebook_id, title, ipynb, revision=revision
        )

    async def delete(self, owner: str | None, notebook_id: str) -> bool:
        return await self._inner.delete(owner, notebook_id)


async def test_expired_result_save_failure_is_retried_on_next_load(
    store: NotebookStore,
) -> None:
    """Consecutive expiry save failures retry until persisted, then stop writing."""
    clock = ManualClock()
    book_id = await _book_stored_at_day_zero(store, clock, 30)
    flaky = FlakySaveStore(store)
    flaky.failures_remaining = 2

    clock.now = 1_000_000.0 + 31 * DAY
    panel = ScriptedNotebooks(
        flaky,
        {},
        policy=_policy(),
        retention_days=30,
        clock=clock,
    )
    await panel.load_owner("ana")
    assert flaky.save_failures == 1
    book = panel.of("ana")[0]
    assert book.cells[0].outputs == []
    assert book.cells[0].unsaved is not None
    assert "30 days" in book.cells[0].unsaved
    assert "output_retention_days" in book.cells[0].unsaved
    assert "paid: 12" in _outputs_in(await store.load("ana", book_id))

    # A second consecutive save failure must keep the retry pending.
    await panel.load_owner("ana")
    assert flaky.save_failures == 2
    assert "paid: 12" in _outputs_in(await store.load("ana", book_id))

    # Third load succeeds and persists the expiry and unsaved reason.
    await panel.load_owner("ana")
    persisted = await store.load("ana", book_id)
    assert persisted is not None
    assert "paid: 12" not in _outputs_in(persisted)
    assert book.cells[0].unsaved is not None
    assert "30 days" in book.cells[0].unsaved
    assert "output_retention_days" in book.cells[0].unsaved
    stored_unsaved = persisted.ipynb["cells"][0]["metadata"]["beanie"].get(
        "unsaved"
    )
    assert stored_unsaved is not None
    assert "30 days" in stored_unsaved
    assert "output_retention_days" in stored_unsaved

    # Once persisted, a subsequent load_owner must not call store.save again.
    calls_after_retry = flaky.save_calls
    flaky.failures_remaining = 1
    await panel.load_owner("ana")
    assert flaky.save_calls == calls_after_retry
    assert flaky.save_failures == 2


async def test_held_book_expired_save_failure_is_retried_on_next_load(
    store: NotebookStore,
) -> None:
    """An already-held book retries across consecutive save failures and stops once saved."""
    clock = ManualClock()
    book_id = await _book_stored_at_day_zero(store, clock, 1)
    flaky = FlakySaveStore(store)
    panel = ScriptedNotebooks(
        flaky,
        {},
        policy=_policy(),
        retention_days=1,
        clock=clock,
    )
    await panel.load_owner("ana")
    assert panel.of("ana")[0].cells[0].outputs

    flaky.failures_remaining = 2
    clock.now += 3 * DAY
    await panel.load_owner("ana")
    assert flaky.save_failures == 1
    book = panel.of("ana")[0]
    assert book.cells[0].outputs == []
    assert book.cells[0].unsaved is not None
    assert "1 days" in book.cells[0].unsaved
    assert "output_retention_days" in book.cells[0].unsaved
    assert "paid: 12" in _outputs_in(await store.load("ana", book_id))

    # A second consecutive save failure keeps retry armed.
    await panel.load_owner("ana")
    assert flaky.save_failures == 2
    assert "paid: 12" in _outputs_in(await store.load("ana", book_id))

    # Third load succeeds and persists the expiry and unsaved reason.
    await panel.load_owner("ana")
    persisted = await store.load("ana", book_id)
    assert persisted is not None
    assert "paid: 12" not in _outputs_in(persisted)
    assert book.cells[0].unsaved is not None
    assert "1 days" in book.cells[0].unsaved
    assert "output_retention_days" in book.cells[0].unsaved
    stored_unsaved = persisted.ipynb["cells"][0]["metadata"]["beanie"].get(
        "unsaved"
    )
    assert stored_unsaved is not None
    assert "1 days" in stored_unsaved
    assert "output_retention_days" in stored_unsaved

    # Once persisted, a subsequent load_owner must not call store.save again.
    calls_after_retry = flaky.save_calls
    flaky.failures_remaining = 1
    await panel.load_owner("ana")
    assert flaky.save_calls == calls_after_retry
    assert flaky.save_failures == 2


async def test_missing_age_save_failure_is_retried_on_next_load(
    store: NotebookStore,
) -> None:
    """Consecutive save failures when backfilling saved_at retry until persisted, then stop writing."""
    clock = ManualClock()
    book_id = await _book_stored_at_day_zero(store, clock, None)
    stored = await store.load("ana", book_id)
    assert stored is not None
    stored.ipynb["cells"][0]["metadata"]["beanie"].pop("saved_at", None)
    await store.save(
        "ana", book_id, stored.title, stored.ipynb, revision=stored.revision
    )

    flaky = FlakySaveStore(store)
    flaky.failures_remaining = 2
    panel = ScriptedNotebooks(
        flaky,
        {},
        policy=_policy(),
        retention_days=30,
        clock=clock,
    )
    await panel.load_owner("ana")
    assert flaky.save_failures == 1
    still_missing = await store.load("ana", book_id)
    assert still_missing is not None
    assert (
        "saved_at" not in still_missing.ipynb["cells"][0]["metadata"]["beanie"]
    )

    # Second consecutive save failure keeps retry armed.
    await panel.load_owner("ana")
    assert flaky.save_failures == 2
    still_missing_again = await store.load("ana", book_id)
    assert still_missing_again is not None
    assert (
        "saved_at"
        not in still_missing_again.ipynb["cells"][0]["metadata"]["beanie"]
    )

    # Third load succeeds and persists saved_at.
    await panel.load_owner("ana")
    persisted = await store.load("ana", book_id)
    assert persisted is not None
    assert (
        persisted.ipynb["cells"][0]["metadata"]["beanie"]["saved_at"]
        == clock.now
    )

    # Once persisted, a subsequent load_owner must not call store.save again.
    calls_after_retry = flaky.save_calls
    flaky.failures_remaining = 1
    await panel.load_owner("ana")
    assert flaky.save_calls == calls_after_retry
    assert flaky.save_failures == 2
