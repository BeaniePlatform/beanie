"""Scenario tests for notebook Cross-Surface Parity (NB-51, NB-52, NB-54, NB-55)."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._rights import Right
from beanie.exceptions import NotebookError
from beanie.notebook import NotebookLimits, setup
from beanie.notebook import _session as session_module
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol, worker
from beanie.notebook._limits import cut_numbers
from beanie.platform.admin._notebook_store import CollectionStore, FileStore
from beanie.platform.admin._notebooks import clean_outputs
from tests.support.database import (
    dsn_with_database,
    init_on,
    scratch_database,
    server_dsn,
)
from tests.support.notebook_runner import (
    LocalNotebooks,
    container_worker,
    describe_module,
    find_table,
    local_module,
    run_worker_cell,
)

pytestmark = pytest.mark.scenario


@pytest.fixture
async def notebook_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("nb_scenario_parity") as db:
        yield db


@pytest.fixture(autouse=True)
def _reset_session() -> Any:
    session_module.forget()
    yield
    session_module.forget()


async def test_six_cut_in_process_limits_produce_identical_truncation_in_local_and_container(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-51: Custom 6 CUT_IN_THE_PROCESS limits produce matching truncation markers in local & container."""
    limits = NotebookLimits(
        max_text=40,
        max_stream=40,
        max_rows=3,
        max_columns=3,
        max_cell_text=10,
        max_error_message=30,
    )
    source = (
        "from beanie import Document\n\n"
        "class ParityRow(Document):\n"
        "    title: str\n\n"
        "    class Settings:\n"
        '        name = "parity_rows"\n'
    )
    module_name = "nb_scenario_parity_limits"

    cells = [
        ("text", '"A" * 100'),
        ("stream", 'print("B" * 100)'),
        (
            "table",
            '[{"c1": "long-cell-value-here", "c2": i, "c3": i, "c4": i, "c5": i} for i in range(6)]',
        ),
        ("error", 'raise RuntimeError("E" * 80)'),
    ]

    local_results: dict[str, Any] = {}
    with local_module(tmp_path, module_name, source):
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name], limits=limits
        )
        try:
            book = notebooks.create("owner", "Limits Parity")
            for key, code in cells:
                c = book.add_cell()
                book.set_code(c.id, code)
                local_results[key] = await book.run(c.id)
        finally:
            await notebooks.close()

    # Container kernel with identical limits via SESSION_LIMITS
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    container_results: dict[str, dict[str, Any]] = {}
    with local_module(tmp_path, module_name, source):
        models_json = describe_module(module_name)
        parent, child = socket.socketpair()
        parent.settimeout(10.0)
        task = asyncio.create_task(worker.serve(child))
        reader = parent.makefile("rb")
        try:
            ready = protocol.decode(await asyncio.to_thread(reader.readline))
            assert ready.method == protocol.Method.READY
            parent.sendall(
                protocol.encode(
                    protocol.notification(
                        protocol.Method.SESSION_LIMITS,
                        {"limits": cut_numbers(limits)},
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
            for idx, (key, code) in enumerate(cells, start=1):
                done = await run_worker_cell(
                    parent, reader, idx, f"c{idx}", code
                )
                container_results[key] = done.params
        finally:
            reader.close()
            parent.close()
            child.close()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    # 1. max_text
    assert "[text shown " in local_results["text"].outputs[0]["text"]
    assert "[text shown " in container_results["text"]["outputs"][0]["text"]

    # 2. max_stream
    assert (
        "[more output was cut:" in local_results["stream"].outputs[0]["text"]
    )
    assert (
        "[more output was cut:"
        in container_results["stream"]["outputs"][0]["text"]
    )

    # 3. max_rows, max_columns, max_cell_text
    lt = find_table(local_results["table"].outputs)
    ct = find_table(container_results["table"]["outputs"])
    assert len(lt["rows"]) == len(ct["rows"]) == 3
    assert len(lt["columns"]) == len(ct["columns"]) == 3
    assert lt["truncated"] is True
    assert ct["truncated"] is True
    assert len(lt["rows"][0][0]["text"]) <= 12
    assert len(ct["rows"][0][0]["text"]) <= 12

    # 4. max_error_message
    assert len(local_results["error"].error["message"]) < 80
    assert len(container_results["error"]["error"]["message"]) < 80


async def test_invalid_chart_calls_raise_matching_chart_error_and_clean_outputs_renders_notice(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-52: Invalid chart calls raise identical ChartError in local & container; clean_outputs shows notice."""
    source = (
        "from beanie import Document\n\n"
        "class ChartItem(Document):\n"
        "    name: str\n\n"
        "    class Settings:\n"
        '        name = "chart_items"\n'
    )
    module_name = "nb_scenario_chart_parity"
    bad_calls = [
        "chart.bar({})",
        "chart.bar({'a': [True]})",
        "chart.line({'a': float('inf')})",
        "chart.bar({'a': 1e16})",
        "chart.bar({'a': 1e-8})",
    ]
    probe = (
        "from beanie.exceptions import ChartError\n"
        "try:\n"
        "    {call}\n"
        "    out = ('UNEXPECTED_PASS', '', False)\n"
        "except ChartError as err:\n"
        "    out = ('ChartError', str(err), bool(err.beanie_hint))\n"
        "out\n"
    )

    local_out: list[str] = []
    with local_module(tmp_path, module_name, source):
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Chart Parity")
            for call in bad_calls:
                c = book.add_cell()
                book.set_code(c.id, probe.format(call=call))
                ran = await book.run(c.id)
                assert ran.status == "ok", (call, ran.error)
                local_out.append(ran.outputs[0]["text"])
        finally:
            await notebooks.close()

    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    rights = RightsProfile(
        held={"chart_items": frozenset({Right.READ})},
        sensitive={"chart_items": False},
    )
    container_out: list[str] = []
    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        for idx, call in enumerate(bad_calls, start=1):
            done = await run_worker_cell(
                parent, reader, idx, f"c{idx}", probe.format(call=call)
            )
            assert done.params["status"] == "ok", (call, done.params)
            container_out.append(done.params["outputs"][0]["text"])

    assert local_out == container_out
    for text in local_out:
        assert "'ChartError'" in text
        assert "True)" in text
        assert "UNEXPECTED_PASS" not in text

    # Panel clean_outputs renders "The chart cannot be drawn: <reason>" while keeping other outputs
    cleaned = clean_outputs(
        [
            {"type": "text", "text": "before"},
            {
                "type": "chart",
                "kind": "bar",
                "columns": {"x": [], "y": []},
                "x": "x",
                "y": "y",
                "options": {},
            },
            {"type": "text", "text": "after"},
        ],
        NotebookLimits(),
    )
    assert cleaned[0] == {"type": "text", "text": "before"}
    assert "The chart cannot be drawn:" in cleaned[1]["text"]
    assert cleaned[2] == {"type": "text", "text": "after"}


async def test_setup_parity_across_local_container_and_standalone_environments(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-54: setup() returns equivalent NotebookSession and refuses setup(uri=...) in all 3 environments."""
    source = (
        "from beanie import Document\n\n"
        "class CatalogItem(Document):\n"
        "    title: str\n\n"
        "    class Settings:\n"
        '        name = "parity_catalog_items"\n'
    )
    module_name = "nb_scenario_setup_parity"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.CatalogItem)
        await mod.CatalogItem(title="Widget").insert()

        other_uri = urlunsplit(("mongodb", "other.example", "/db", "", ""))
        check_code = (
            "from beanie.exceptions import NotebookError\n"
            "from beanie.notebook import setup\n"
            "s = await setup()\n"
            "rows = await CatalogItem.find().to_list()\n"
            "try:\n"
            f"    await setup(uri={other_uri!r})\n"
            '    reinit = "UNEXPECTED_PASS"\n'
            "except NotebookError as err:\n"
            "    reinit = (err.beanie_code, bool(err.beanie_hint))\n"
            "(s.client is not None, s.db is not None, s.chart is not None, len(rows), reinit)\n"
        )

        # 1. Local panel kernel
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Setup Parity")
            c = book.add_cell()
            book.set_code(c.id, check_code)
            ran = await book.run(c.id)
            assert ran.status == "ok", (ran.error, ran.note)
            assert (
                "(True, True, True, 1, ('setup', True))"
                in ran.outputs[0]["text"]
            )
        finally:
            await notebooks.close()

        # 2. Standalone script environment
        monkeypatch.setenv(
            "BEANIE_NOTEBOOK_URI", dsn_with_database(notebook_db.name)
        )
        monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
        session = await setup()
        try:
            assert session.client is not None
            assert session.db is not None
            assert session.chart is not None
            assert len(await mod.CatalogItem.find().to_list()) == 1
            with pytest.raises(NotebookError) as caught:
                await setup(uri=other_uri)
            assert caught.value.beanie_code == "setup"
            assert caught.value.beanie_hint
        finally:
            await session.client.close()
            session_module.forget()

    # 3. Container kernel
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    rights = RightsProfile(
        held={"parity_catalog_items": frozenset({Right.READ})},
        sensitive={"parity_catalog_items": False},
    )
    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        done = await run_worker_cell(parent, reader, 1, "c1", check_code)
        assert done.params["status"] == "ok", done.params
        assert (
            "(True, True, True, 1, ('setup', True))"
            in done.params["outputs"][0]["text"]
        )


async def test_file_store_and_collection_store_share_identical_contract(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
) -> None:
    """NB-55: FileStore and CollectionStore enforce identical save, load, list, delete, size, conflict, owner rules."""
    limits = NotebookLimits(max_file_compressed=300)
    file_store = FileStore(tmp_path / "nb_files", limits=limits)
    coll_store = CollectionStore(
        notebook_db["_beanie_admin_parity_store"], limits=limits
    )

    sample_ipynb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {
                "cell_type": "code",
                "id": "c1",
                "source": "1 + 1",
                "metadata": {},
                "outputs": [],
            }
        ],
    }
    huge_ipynb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {
                "cell_type": "code",
                "id": "c1",
                "source": json.dumps(list(range(400))),
                "metadata": {},
                "outputs": [],
            }
        ],
    }

    for store in (file_store, coll_store):
        # Save rev None -> 1
        saved1 = await store.save(
            "ana", "nb1", "Analysis", sample_ipynb, revision=None
        )
        assert saved1.revision == 1
        assert saved1.title == "Analysis"

        # Load & list for owner
        loaded = await store.load("ana", "nb1")
        assert loaded is not None
        assert loaded.revision == 1
        listed = await store.list_of("ana")
        assert [item.id for item in listed] == ["nb1"]

        # Cross-owner isolation (bob cannot load, list, or delete ana's notebook)
        assert await store.load("bob", "nb1") is None
        assert await store.list_of("bob") == []
        assert await store.delete("bob", "nb1") is False

        # Save rev 1 -> 2
        saved2 = await store.save(
            "ana", "nb1", "Analysis v2", sample_ipynb, revision=1
        )
        assert saved2.revision == 2

        # Stale revision 1 -> NotebookError(code='conflict')
        with pytest.raises(NotebookError) as conflict_err:
            await store.save("ana", "nb1", "Stale", sample_ipynb, revision=1)
        assert conflict_err.value.beanie_code == "conflict"
        assert conflict_err.value.beanie_hint

        # Oversized notebook -> NotebookError(code='notebook_size')
        with pytest.raises(NotebookError) as size_err:
            await store.save(
                "ana", "nb2", "Too Big", huge_ipynb, revision=None
            )
        assert size_err.value.beanie_code == "notebook_size"
        assert size_err.value.beanie_hint

        # Delete removes notebook cleanly
        assert await store.delete("ana", "nb1") is True
        assert await store.load("ana", "nb1") is None
