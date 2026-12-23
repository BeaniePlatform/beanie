"""Scenario tests for notebook Edge & Scale Corners: empty cells and multi-notebook isolation (NB-56, NB-61)."""

from __future__ import annotations

import asyncio
import importlib
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._rights import Right
from beanie.notebook import _session as session_module
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol
from tests.support.database import init_on, scratch_database, server_dsn
from tests.support.notebook_runner import (
    LocalNotebooks,
    container_worker,
    local_module,
    run_worker_cell,
)
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario


@pytest.fixture
async def notebook_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("nb_scenario_edge") as db:
        yield db


@pytest.fixture(autouse=True)
def _reset_session() -> Any:
    session_module.forget()
    yield
    session_module.forget()


async def test_empty_comment_none_empty_list_and_empty_dict_cells_in_local_and_container(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-56: Empty, comment-only, and None cells yield outputs==[]; [] and {} render as plain text."""
    source = (
        "from beanie import Document\n\n"
        "class EmptyNote(Document):\n"
        "    title: str\n\n"
        "    class Settings:\n"
        '        name = "empty_notes"\n'
    )
    module_name = "nb_scenario_empty_notes"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.EmptyNote)

        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Empty Cells")
            for empty_code in ("", "# nothing", "None"):
                c = book.add_cell()
                book.set_code(c.id, empty_code)
                ran = await book.run(c.id)
                assert ran.status == "ok", (empty_code, ran.error)
                assert ran.outputs == []

            for code, expected in (
                ("await EmptyNote.find().to_list()", "[]"),
                ("{}", "{}"),
            ):
                c = book.add_cell()
                book.set_code(c.id, code)
                ran = await book.run(c.id)
                assert ran.status == "ok", (code, ran.error)
                assert len(ran.outputs) == 1
                assert ran.outputs[0]["type"] == "text"
                assert ran.outputs[0]["text"] == expected
        finally:
            await notebooks.close()

    # Container kernel
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    rights = RightsProfile(
        held={"empty_notes": frozenset({Right.READ})},
        sensitive={"empty_notes": False},
    )
    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        req_id = 1
        for empty_code in ("", "# nothing", "None"):
            done = await run_worker_cell(
                parent, reader, req_id, f"c{req_id}", empty_code
            )
            req_id += 1
            assert done.params["status"] == "ok", done.params
            assert done.params["outputs"] == []

        for code, expected in (
            ("await EmptyNote.find().to_list()", "[]"),
            ("{}", "{}"),
        ):
            done = await run_worker_cell(
                parent, reader, req_id, f"c{req_id}", code
            )
            req_id += 1
            assert done.params["status"] == "ok", done.params
            assert len(done.params["outputs"]) == 1
            assert done.params["outputs"][0]["type"] == "text"
            assert done.params["outputs"][0]["text"] == expected


async def test_multi_notebook_workers_isolate_namespaces_and_failure_per_owner(
    tmp_path: Path,
) -> None:
    """NB-61: One supervisor isolates ana's nb1 & nb2 kernels; crashing nb2 keeps nb1 alive; bob is separate."""

    def _start_supervisor() -> subprocess.Popen[bytes]:
        env = dict(os.environ)
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
        )
        proc = subprocess.Popen(
            [
                sys.executable,
                "-P",
                "-m",
                "beanie.notebook._kernel.supervisor",
                "--start-timeout",
                "6",
            ],
            cwd=tmp_path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        assert proc.stdout is not None
        ready = protocol.decode(proc.stdout.readline())
        assert ready.method == protocol.Method.READY
        return proc

    async def _run_in_kernel(
        proc: subprocess.Popen[bytes],
        req_id: int,
        cell_id: str,
        code: str,
        *,
        kernel: str | None = None,
    ) -> protocol.Message:
        assert proc.stdin is not None
        assert proc.stdout is not None
        params: dict[str, Any] = {"id": cell_id, "code": code}
        if kernel is not None:
            params["kernel"] = kernel
        proc.stdin.write(
            protocol.encode(
                protocol.request(req_id, protocol.Method.CELL_RUN, params)
            )
        )
        proc.stdin.flush()
        while True:
            line = await asyncio.to_thread(proc.stdout.readline)
            assert line, "supervisor closed stdout unexpectedly"
            msg = protocol.decode(line)
            if msg.method == protocol.Method.CELL_DONE:
                return msg

    ana_proc = await asyncio.to_thread(_start_supervisor)
    bob_proc = await asyncio.to_thread(_start_supervisor)
    try:
        # ana runs nb1 ("main") with x = 1 and nb2 ("k-nb2") with x = 2 in the SAME supervisor
        d1 = await _run_in_kernel(ana_proc, 1, "c1", "x = 1; x")
        assert d1.params["status"] == "ok"
        assert d1.params["outputs"][0]["text"] == "1"

        d2 = await _run_in_kernel(
            ana_proc, 2, "c2", "x = 2; x", kernel="k-nb2"
        )
        assert d2.params["status"] == "ok"
        assert d2.params["outputs"][0]["text"] == "2"

        # bob runs nb3 in a completely separate supervisor with x = 99
        dbob = await _run_in_kernel(bob_proc, 1, "c1", "x = 99; x")
        assert dbob.params["status"] == "ok"
        assert dbob.params["outputs"][0]["text"] == "99"

        # Verify namespace isolation: ana's nb1 still sees x == 1
        d1_check = await _run_in_kernel(ana_proc, 3, "c3", "x")
        assert d1_check.params["status"] == "ok"
        assert d1_check.params["outputs"][0]["text"] == "1"

        # Crash ana's nb2 kernel (os._exit(1)) -> nb2 fails, but nb1 stays alive with x == 1!
        d2_crash = await _run_in_kernel(
            ana_proc,
            4,
            "c4",
            "import os; os._exit(1)",
            kernel="k-nb2",
        )
        assert d2_crash.params["status"] != "ok"

        d1_still_alive = await _run_in_kernel(ana_proc, 5, "c5", "x")
        assert d1_still_alive.params["status"] == "ok"
        assert d1_still_alive.params["outputs"][0]["text"] == "1"

        # bob's supervisor is completely unaffected
        dbob_check = await _run_in_kernel(bob_proc, 2, "c2", "x")
        assert dbob_check.params["status"] == "ok"
        assert dbob_check.params["outputs"][0]["text"] == "99"
    finally:
        for proc in (ana_proc, bob_proc):
            if proc.stdin is not None:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=5)
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
