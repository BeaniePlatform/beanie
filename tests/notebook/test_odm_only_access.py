"""Feature tests for ODM-only notebook cell access (no `db` handle in globals)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._rights import Right
from beanie.notebook import _session as session_module
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol, worker
from beanie.notebook._kernel.cell import run_cell
from beanie.notebook._kernel.chart import Chart
from beanie.notebook._limits import LIMITS
from beanie.platform.admin import _notebook_runner as runner
from beanie.platform.introspection._description import describe_models
from beanie.platform.introspection._import import import_documents
from tests.support.database import (
    dsn_with_database,
    scratch_database,
    server_dsn,
)
from tests.support.notebook_runner import (
    remove_sys_path,
    with_sys_path,
    write_importable_module,
)

pytestmark = pytest.mark.feature


@pytest.fixture
async def notebook_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("nb_odm_only") as db:
        yield db


def _write_catalog_models(tmp_path: Path, module_name: str) -> None:
    write_importable_module(
        tmp_path,
        module_name,
        "from beanie import Document\n\n"
        "class CatalogItem(Document):\n"
        "    title: str\n"
        "    kind: str\n\n"
        "    class Settings:\n"
        '        name = "catalog_items"\n\n'
        "class PrivateLedger(Document):\n"
        "    entry: str\n\n"
        "    class Settings:\n"
        '        name = "private_ledgers"\n',
    )


def _describe_module(module_name: str) -> str:
    found = import_documents([module_name], "BEANIE_NOTEBOOK_MODELS")
    return json.dumps(describe_models(list(found.values())).data)


async def _run_worker_cell(
    parent: socket.socket,
    reader: Any,
    req_id: int,
    cell_id: str,
    code: str,
) -> tuple[protocol.Message, list[protocol.Message]]:
    parent.sendall(
        protocol.encode(
            protocol.request(
                req_id,
                protocol.Method.CELL_RUN,
                {"id": cell_id, "code": code},
            )
        )
    )
    events: list[protocol.Message] = []
    while True:
        msg = protocol.decode(await asyncio.to_thread(reader.readline))
        if msg.method == protocol.Method.CELL_DONE:
            return msg, events
        events.append(msg)


def _output_text(done: protocol.Message) -> str:
    return " ".join(
        str(item.get("text", "")) for item in done.params["outputs"]
    )


async def test_container_worker_omits_db_from_globals_and_allows_fenced_odm_reads(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_odm_only_catalog_models"
    _write_catalog_models(tmp_path, module_name)
    await notebook_db["catalog_items"].insert_many(
        [
            {"title": "Beanie Guide", "kind": "book"},
            {"title": "Desk Lamp", "kind": "gear"},
        ]
    )
    await notebook_db["private_ledgers"].insert_one({"entry": "classified"})

    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    parent, child = socket.socketpair()
    parent.settimeout(5.0)
    task = asyncio.create_task(worker.serve(child))
    reader = parent.makefile("rb")
    try:
        models_json = _describe_module(module_name)
        ready = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ready.method == protocol.Method.READY

        rights_json = RightsProfile(
            held={"catalog_items": frozenset({Right.READ, Right.QUERY})},
            sensitive={"catalog_items": False, "private_ledgers": True},
        ).model_dump_json()

        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_RIGHTS, {"rights": rights_json}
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

        # 1. `db` must not be injected into cell globals; allowed model is present,
        # forbidden model is omitted.
        done_globals, _ = await _run_worker_cell(
            parent,
            reader,
            1,
            "c-globals",
            "('db' in globals(), 'CatalogItem' in globals(), 'PrivateLedger' in globals())",
        )
        assert done_globals.params["status"] == protocol.CellStatus.OK
        assert "(False, True, False)" in _output_text(done_globals)

        # Referencing `db` directly raises NameError naming `db`.
        done_name_err, _ = await _run_worker_cell(
            parent, reader, 2, "c-db", "db"
        )
        assert done_name_err.params["status"] == protocol.CellStatus.ERROR
        assert done_name_err.params["error"]["name"] == "NameError"
        assert "db" in done_name_err.params["error"]["message"]

        # 2. ODM find() works and records the collection read.
        done_find, _ = await _run_worker_cell(
            parent,
            reader,
            3,
            "c-find",
            "docs = await CatalogItem.find(CatalogItem.kind == 'book').to_list()\n"
            "[d.title for d in docs]",
        )
        assert done_find.params["status"] == protocol.CellStatus.OK
        assert "Beanie Guide" in _output_text(done_find)
        assert done_find.params["reads"] == ["catalog_items"]

        # 3. ODM find().raw() works under notebook rights and records the read.
        done_raw, _ = await _run_worker_cell(
            parent,
            reader,
            4,
            "c-raw",
            "rows = await CatalogItem.find(CatalogItem.kind == 'gear').raw().to_list()\n"
            "[r['title'] for r in rows]",
        )
        assert done_raw.params["status"] == protocol.CellStatus.OK
        assert "Desk Lamp" in _output_text(done_raw)
        assert done_raw.params["reads"] == ["catalog_items"]

        # 4. ODM aggregate() works and records the read.
        done_agg, _ = await _run_worker_cell(
            parent,
            reader,
            5,
            "c-agg",
            "await CatalogItem.aggregate([\n"
            "    {'$match': {'kind': 'book'}},\n"
            "    {'$project': {'_id': 0, 'title': 1}},\n"
            "]).to_list()",
        )
        assert done_agg.params["status"] == protocol.CellStatus.OK
        assert done_agg.params["outputs"][0]["type"] == "table"
        assert "Beanie Guide" in str(done_agg.params["outputs"][0]["rows"])
        assert done_agg.params["reads"] == ["catalog_items"]

        # 5. Model.beanie_model.database() exposes the real AsyncDatabase and runs a DB op.
        done_model_db, _ = await _run_worker_cell(
            parent,
            reader,
            6,
            "c-model-db",
            "model_db = CatalogItem.beanie_model.database()\n"
            "ping = await model_db.raw.command('ping')\n"
            "(model_db.name, type(model_db.raw).__name__, int(ping['ok']))",
        )
        assert done_model_db.params["status"] == protocol.CellStatus.OK
        assert f"('{notebook_db.name}', 'AsyncDatabase', 1)" in _output_text(
            done_model_db
        )

        # 6. setup() returns the real AsyncDatabase and allowed models.
        done_setup, _ = await _run_worker_cell(
            parent,
            reader,
            7,
            "c-setup",
            "from beanie.notebook import setup\n"
            "nb = await setup()\n"
            "(nb.db.name, type(nb.db).__name__, [m.__name__ for m in nb.models])",
        )
        assert done_setup.params["status"] == protocol.CellStatus.OK
        assert (
            f"('{notebook_db.name}', 'AsyncDatabase', ['CatalogItem'])"
            in _output_text(done_setup)
        )

        # 7. Writes through the fenced model are refused with code, text, and hint.
        done_write, _ = await _run_worker_cell(
            parent,
            reader,
            8,
            "c-write",
            "from beanie.exceptions import NotebookError\n"
            "try:\n"
            "    await CatalogItem(title='Blocked', kind='book').insert()\n"
            "    result = None\n"
            "except NotebookError as err:\n"
            "    result = (err.beanie_code, str(err), err.beanie_hint)\n"
            "result",
        )
        assert done_write.params["status"] == protocol.CellStatus.OK
        write_text = _output_text(done_write)
        assert "'guard'" in write_text
        assert "not offered: this notebook is read only" in write_text
        assert (
            "Read with find, aggregate, count_documents or distinct"
            in write_text
        )

        # 8. Write pipelines ($out / $merge) are refused with code, text, and hint.
        done_out, _ = await _run_worker_cell(
            parent,
            reader,
            9,
            "c-out",
            "try:\n"
            "    await CatalogItem.aggregate([{'$out': 'copied_items'}]).to_list()\n"
            "    result = None\n"
            "except NotebookError as err:\n"
            "    result = (err.beanie_code, str(err), err.beanie_hint)\n"
            "result",
        )
        assert done_out.params["status"] == protocol.CellStatus.OK
        out_text = _output_text(done_out)
        assert "'guard'" in out_text
        assert "not offered: this notebook is read only" in out_text
        assert (
            "Read with find, aggregate, count_documents or distinct"
            in out_text
        )

        # 9. Pipeline joining a forbidden collection is refused with code, text, and hint.
        done_join, _ = await _run_worker_cell(
            parent,
            reader,
            10,
            "c-join",
            "try:\n"
            "    await CatalogItem.aggregate([\n"
            "        {'$lookup': {'from': 'private_ledgers', 'localField': 'title',\n"
            "         'foreignField': 'entry', 'as': 'hits'}},\n"
            "    ]).to_list()\n"
            "    result = None\n"
            "except NotebookError as err:\n"
            "    result = (err.beanie_code, str(err), err.beanie_hint)\n"
            "result",
        )
        assert done_join.params["status"] == protocol.CellStatus.OK
        join_text = _output_text(done_join)
        assert "'guard'" in join_text
        assert (
            "collection private_ledgers is not allowed for your role"
            in join_text
        )
        assert "allowed: catalog_items" in join_text
        assert "Read one of the allowed collections" in join_text

        parent.sendall(
            protocol.encode(
                protocol.notification(protocol.Method.SESSION_EXIT)
            )
        )
        await asyncio.wait_for(task, timeout=5.0)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        reader.close()
        parent.close()
        child.close()
        session_module.forget()
        remove_sys_path(added, [module_name])


async def test_container_worker_without_rights_omits_db_and_prepares_models(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_odm_only_unfenced_models"
    _write_catalog_models(tmp_path, module_name)
    await notebook_db["catalog_items"].insert_one(
        {"title": "Open Book", "kind": "book"}
    )

    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    parent, child = socket.socketpair()
    parent.settimeout(5.0)
    task = asyncio.create_task(worker.serve(child))
    reader = parent.makefile("rb")
    try:
        models_json = _describe_module(module_name)
        ready = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ready.method == protocol.Method.READY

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

        done, _ = await _run_worker_cell(
            parent,
            reader,
            1,
            "c-no-rights-db",
            "docs = await CatalogItem.find().to_list()\n"
            "('db' in globals(), 'client' in globals(), 'chart' in globals(),\n"
            " 'CatalogItem' in globals(), 'PrivateLedger' in globals(), [d.title for d in docs])",
        )
        assert done.params["status"] == protocol.CellStatus.OK
        assert (
            "(False, True, True, True, True, ['Open Book'])"
            in _output_text(done)
        )

        parent.sendall(
            protocol.encode(
                protocol.notification(protocol.Method.SESSION_EXIT)
            )
        )
        await asyncio.wait_for(task, timeout=5.0)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        reader.close()
        parent.close()
        child.close()
        session_module.forget()
        remove_sys_path(added, [module_name])


async def test_fenced_worker_enforces_query_right_and_only_without_sensitive(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_odm_only_rights_edges"
    _write_catalog_models(tmp_path, module_name)
    await notebook_db["catalog_items"].insert_one(
        {"title": "Public Item", "kind": "book"}
    )

    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    parent, child = socket.socketpair()
    parent.settimeout(5.0)
    task = asyncio.create_task(worker.serve(child))
    reader = parent.makefile("rb")
    try:
        models_json = _describe_module(module_name)
        ready = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ready.method == protocol.Method.READY

        # READ only (no QUERY) on catalog_items; READ on sensitive private_ledgers
        # must be dropped by only_without_sensitive=True.
        rights_json = RightsProfile(
            held={
                "catalog_items": frozenset({Right.READ}),
                "private_ledgers": frozenset({Right.READ}),
            },
            sensitive={"catalog_items": False, "private_ledgers": True},
            only_without_sensitive=True,
        ).model_dump_json()

        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_RIGHTS, {"rights": rights_json}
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

        done_find, _ = await _run_worker_cell(
            parent,
            reader,
            1,
            "c-read-only",
            "docs = await CatalogItem.find().to_list()\n"
            "('db' in globals(), 'CatalogItem' in globals(), 'PrivateLedger' in globals(), [d.title for d in docs])",
        )
        assert done_find.params["status"] == protocol.CellStatus.OK
        assert "(False, True, False, ['Public Item'])" in _output_text(
            done_find
        )
        assert done_find.params["reads"] == ["catalog_items"]

        done_agg, _ = await _run_worker_cell(
            parent,
            reader,
            2,
            "c-no-query",
            "from beanie.exceptions import NotebookError\n"
            "try:\n"
            "    await CatalogItem.aggregate([{'$match': {}}]).to_list()\n"
            "    result = None\n"
            "except NotebookError as err:\n"
            "    result = (err.beanie_code, str(err), err.beanie_hint)\n"
            "result",
        )
        assert done_agg.params["status"] == protocol.CellStatus.OK
        agg_text = _output_text(done_agg)
        assert "'guard'" in agg_text
        assert "no aggregate right" in agg_text
        assert "Read one of the allowed collections" in agg_text

        parent.sendall(
            protocol.encode(
                protocol.notification(protocol.Method.SESSION_EXIT)
            )
        )
        await asyncio.wait_for(task, timeout=5.0)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        reader.close()
        parent.close()
        child.close()
        session_module.forget()
        remove_sys_path(added, [module_name])


async def test_fenced_worker_tracks_empty_reads_without_models(
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv("BEANIE_NOTEBOOK_MODELS", raising=False)
    parent, child = socket.socketpair()
    parent.settimeout(5.0)
    task = asyncio.create_task(worker.serve(child))
    reader = parent.makefile("rb")
    try:
        ready = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ready.method == protocol.Method.READY

        rights_json = RightsProfile(
            held={"catalog_items": frozenset({Right.READ})},
            sensitive={"catalog_items": False},
        ).model_dump_json()

        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_RIGHTS, {"rights": rights_json}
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

        done, _ = await _run_worker_cell(
            parent, reader, 1, "c-empty-reads", "('db' in globals(), 'ok')"
        )
        assert done.params["status"] == protocol.CellStatus.OK
        assert "(False, 'ok')" in _output_text(done)
        assert done.params["reads"] == []

        parent.sendall(
            protocol.encode(
                protocol.notification(protocol.Method.SESSION_EXIT)
            )
        )
        await asyncio.wait_for(task, timeout=5.0)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        reader.close()
        parent.close()
        child.close()
        session_module.forget()


async def test_worker_refuses_models_on_invalid_rights_and_missing_database_uri(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_odm_only_invalid_startup"
    _write_catalog_models(tmp_path, module_name)
    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    try:
        models_json = _describe_module(module_name)

        # Case 1: Invalid rights JSON logs warning and never loads models unfenced.
        parent, child = socket.socketpair()
        parent.settimeout(5.0)
        task = asyncio.create_task(worker.serve(child))
        reader = parent.makefile("rb")
        try:
            ready = protocol.decode(await asyncio.to_thread(reader.readline))
            assert ready.method == protocol.Method.READY

            parent.sendall(
                protocol.encode(
                    protocol.notification(
                        protocol.Method.SESSION_RIGHTS, {"rights": "{not-json"}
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
            done, events = await _run_worker_cell(
                parent,
                reader,
                1,
                "c-bad-rights",
                "('db' in globals(), 'CatalogItem' in globals())",
            )
            assert done.params["status"] == protocol.CellStatus.OK
            assert "(False, False)" in _output_text(done)
            assert any(
                ev.method == protocol.Method.LOG
                and "rights" in str(ev.params.get("text", "")).lower()
                for ev in events
            )
            parent.sendall(
                protocol.encode(
                    protocol.notification(protocol.Method.SESSION_EXIT)
                )
            )
            await asyncio.wait_for(task, timeout=5.0)
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            reader.close()
            parent.close()
            child.close()
            session_module.forget()

        # Case 2: Login URI without a database emits SESSION_ERROR and omits models + db.
        parent2, child2 = socket.socketpair()
        parent2.settimeout(5.0)
        task2 = asyncio.create_task(worker.serve(child2))
        reader2 = parent2.makefile("rb")
        try:
            ready2 = protocol.decode(await asyncio.to_thread(reader2.readline))
            assert ready2.method == protocol.Method.READY

            parent2.sendall(
                protocol.encode(
                    protocol.notification(
                        protocol.Method.SESSION_MODELS, {"models": models_json}
                    )
                )
            )
            parent2.sendall(
                protocol.encode(
                    protocol.notification(
                        protocol.Method.SESSION_LOGIN,
                        {"uri": server_dsn()},
                    )
                )
            )
            done2, events2 = await _run_worker_cell(
                parent2,
                reader2,
                1,
                "c-no-db-uri",
                "('db' in globals(), 'CatalogItem' in globals())",
            )
            assert done2.params["status"] == protocol.CellStatus.OK
            assert "(False, False)" in _output_text(done2)
            assert any(
                ev.method == protocol.Method.SESSION_ERROR
                and "names no database"
                in str(ev.params.get("text", "")).lower()
                for ev in events2
            )
            parent2.sendall(
                protocol.encode(
                    protocol.notification(protocol.Method.SESSION_EXIT)
                )
            )
            await asyncio.wait_for(task2, timeout=5.0)
        finally:
            if not task2.done():
                task2.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task2
            reader2.close()
            parent2.close()
            child2.close()
            session_module.forget()
    finally:
        remove_sys_path(added, [module_name])


async def test_local_runner_omits_db_from_globals_and_supports_odm_reads(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_odm_only_local_models"
    _write_catalog_models(tmp_path, module_name)
    await notebook_db["catalog_items"].insert_one(
        {"title": "Local Book", "kind": "book"}
    )

    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", notebook_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    try:
        namespace, names, client = await runner.prepare(Chart())
        try:
            assert "db" not in namespace
            assert {"__name__", "agg", "chart", "CatalogItem"} <= set(
                namespace
            )
            assert "CatalogItem" in names

            # Referencing `db` in a local cell raises NameError naming `db`.
            err_sink: list[Any] = []
            db_err = await run_cell("db", namespace, err_sink, LIMITS)
            assert db_err is not None
            assert db_err["name"] == "NameError"
            assert "db" in db_err["message"]

            # ODM find(), find().raw(), aggregate(), and beanie_model.database() work.
            sink: list[Any] = []
            failed = await run_cell(
                "docs = await CatalogItem.find(CatalogItem.kind == 'book').to_list()\n"
                "raw = await CatalogItem.find().raw().to_list()\n"
                "agg_rows = await CatalogItem.aggregate([\n"
                "    {'$match': {'kind': 'book'}},\n"
                "    {'$project': {'_id': 0, 'title': 1}},\n"
                "]).to_list()\n"
                "model_db = CatalogItem.beanie_model.database()\n"
                "ping = await model_db.raw.command('ping')\n"
                "(docs[0].title, raw[0]['title'], agg_rows[0]['title'],\n"
                " model_db.name, type(model_db.raw).__name__, int(ping['ok']))",
                namespace,
                sink,
                LIMITS,
            )
            assert failed is None
            rendered = str(sink)
            assert (
                f"('Local Book', 'Local Book', 'Local Book', '{notebook_db.name}', 'AsyncDatabase', 1)"
                in rendered
            )
        finally:
            session_module.forget()
            await client.close()
    finally:
        remove_sys_path(added, [module_name])


async def test_uuid_fields_render_as_canonical_strings_in_raw_and_aggregate_tables(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_uuid_table_models"
    write_importable_module(
        tmp_path,
        module_name,
        "from uuid import UUID, uuid4\n"
        "from pydantic import Field\n"
        "from beanie import Document\n\n"
        "class UuidRecord(Document):\n"
        "    id: UUID = Field(default_factory=uuid4)\n"
        "    token: UUID\n"
        "    label: str\n\n"
        "    class Settings:\n"
        '        name = "uuid_records"\n',
    )
    uid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    tok = uuid.UUID("87654321-4321-8765-4321-876543218765")

    added = with_sys_path(tmp_path)
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", notebook_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    try:
        namespace, _, client = await runner.prepare(Chart())
        try:
            seed_sink: list[Any] = []
            seed_err = await run_cell(
                f"from uuid import UUID\n"
                f"await UuidRecord(id=UUID({str(uid)!r}), token=UUID({str(tok)!r}), label='hello').insert()",
                namespace,
                seed_sink,
                LIMITS,
            )
            assert seed_err is None, seed_err

            for expr in (
                "await UuidRecord.find().to_list()",
                "await UuidRecord.find().raw().to_list()",
                "await UuidRecord.aggregate([{'$match': {}}]).to_list()",
            ):
                sink: list[Any] = []
                err = await run_cell(expr, namespace, sink, LIMITS)
                assert err is None, (expr, err)
                assert len(sink) == 1
                table = sink[0]
                assert table["type"] == "table"
                cols = table["columns"]
                row = table["rows"][0]
                by_col = dict(zip(cols, row, strict=True))
                assert by_col["_id"]["kind"] == "id", (expr, by_col["_id"])
                assert by_col["_id"]["text"] == str(uid), (expr, by_col["_id"])
                assert by_col["token"]["kind"] == "id", (expr, by_col["token"])
                assert by_col["token"]["text"] == str(tok), (
                    expr,
                    by_col["token"],
                )
        finally:
            session_module.forget()
            await client.close()
    finally:
        remove_sys_path(added, [module_name])


async def test_local_and_container_kernels_expose_client_global_and_omit_db(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    module_name = "nb_client_parity_models"
    _write_catalog_models(tmp_path, module_name)
    added = with_sys_path(tmp_path)
    expr = (
        "from beanie.notebook import setup\n"
        "('db' in globals(), 'client' in globals(), 'chart' in globals(), "
        "type(client).__name__, (await setup()).client is client)"
    )
    try:
        # 1. Local runner
        monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
        monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", notebook_db.name)
        monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
        namespace, _, client = await runner.prepare(Chart())
        try:
            local_sink: list[Any] = []
            local_err = await run_cell(expr, namespace, local_sink, LIMITS)
            assert local_err is None, local_err
            assert (
                "(False, True, True, 'AsyncMongoClient', True)"
                in str(local_sink)
            )
            ping_sink: list[Any] = []
            ping_err = await run_cell(
                "int((await client.admin.command('ping'))['ok'])",
                namespace,
                ping_sink,
                LIMITS,
            )
            assert ping_err is None, ping_err
            assert ping_sink == [{"type": "text", "text": "1"}]
        finally:
            session_module.forget()
            await client.close()

        # 2. Container worker
        monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
        parent, child = socket.socketpair()
        parent.settimeout(5.0)
        task = asyncio.create_task(worker.serve(child))
        reader = parent.makefile("rb")
        try:
            models_json = _describe_module(module_name)
            ready = protocol.decode(await asyncio.to_thread(reader.readline))
            assert ready.method == protocol.Method.READY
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
            done, _ = await _run_worker_cell(
                parent, reader, 1, "c-client-parity", expr
            )
            assert done.params["status"] == protocol.CellStatus.OK
            assert (
                "(False, True, True, 'AsyncMongoClient', True)"
                in _output_text(done)
            )
            parent.sendall(
                protocol.encode(
                    protocol.notification(protocol.Method.SESSION_EXIT)
                )
            )
            await asyncio.wait_for(task, timeout=5.0)
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            reader.close()
            parent.close()
            child.close()
            session_module.forget()
    finally:
        remove_sys_path(added, [module_name])
