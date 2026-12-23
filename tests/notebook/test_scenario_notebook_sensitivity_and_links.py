"""Scenario tests for notebook Sensitive[T] masking, reveal, export, and container kernel tainting."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._rights import Right
from beanie.notebook import _session as session_module
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol, worker
from beanie.platform.admin._notebook_outputs import OutputPolicy
from beanie.platform.admin._notebook_store import CollectionStore
from beanie.platform.admin._notebooks import Notebooks, Result, to_ipynb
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
    local_module,
    run_worker_cell,
)

pytestmark = pytest.mark.scenario


@pytest.fixture
async def notebook_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("nb_scenario_sens") as db:
        yield db


@pytest.fixture(autouse=True)
def _reset_session() -> Any:
    session_module.forget()
    yield
    session_module.forget()


class RealWorkerProcess:
    """ProcessLike backed by a real in-process container `worker.serve` over socketpair."""

    reads_known = True

    def __init__(
        self,
        uri: str,
        models_json: str,
        rights: RightsProfile,
    ) -> None:
        self._uri = uri
        self._models_json = models_json
        self._rights = rights
        self.models: list[str] = []
        self.alive = False
        self._parent: socket.socket | None = None
        self._child: socket.socket | None = None
        self._reader: Any = None
        self._task: asyncio.Task[None] | None = None
        self._seq = 0

    async def start(self) -> None:
        parent, child = socket.socketpair()
        parent.settimeout(10.0)
        self._parent = parent
        self._child = child
        self._reader = parent.makefile("rb")
        self._task = asyncio.create_task(worker.serve(child))
        ready = protocol.decode(await asyncio.to_thread(self._reader.readline))
        assert ready.method == protocol.Method.READY
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_RIGHTS,
                    {"rights": self._rights.model_dump_json()},
                )
            )
        )
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_MODELS,
                    {"models": self._models_json},
                )
            )
        )
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_LOGIN,
                    {"uri": self._uri},
                )
            )
        )
        self.alive = True

    async def run(self, cell_id: str, code: str, timeout: float) -> Result:
        assert self._parent is not None
        assert self._reader is not None
        self._seq += 1
        self._parent.sendall(
            protocol.encode(
                protocol.request(
                    self._seq,
                    protocol.Method.CELL_RUN,
                    {"id": cell_id, "code": code},
                )
            )
        )
        while True:
            msg = protocol.decode(
                await asyncio.to_thread(self._reader.readline)
            )
            if msg.method == protocol.Method.SESSION_ERROR:
                raise AssertionError(f"worker SESSION_ERROR: {msg.params}")
            if msg.method == protocol.Method.CELL_DONE:
                params = msg.params
                status = str(params["status"])
                return Result(
                    status=status,
                    outputs=list(params.get("outputs", [])),
                    error=params.get("error"),
                    note=params.get("note"),
                    reads=tuple(params.get("reads", ())),
                )

    async def send(self, message: dict[str, Any]) -> None:
        await asyncio.sleep(0)

    async def kill(self) -> None:
        self.alive = False
        if self._reader is not None:
            self._reader.close()
            self._reader = None
        if self._parent is not None:
            self._parent.close()
            self._parent = None
        if self._child is not None:
            self._child.close()
            self._child = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


class WorkerNotebooks(Notebooks):
    """Notebooks manager using real container worker.serve + real CollectionStore + OutputPolicy."""

    def __init__(
        self,
        uri: str,
        database: str,
        models_json: str,
        rights: RightsProfile,
        *,
        store: CollectionStore,
        policy: OutputPolicy,
    ) -> None:
        super().__init__(uri, database, [], store=store, policy=policy)
        self._uri = uri
        self._models_json = models_json
        self._rights = rights

    def _new_process(self, owner: str) -> RealWorkerProcess:
        return RealWorkerProcess(self._uri, self._models_json, self._rights)


async def test_sensitive_field_masking_reveal_export_and_container_kernel_tainting(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-17: Sensitive[str] masking, .reveal(), export, and container kernel tainting."""
    source = (
        "from beanie import Document\n"
        "from beanie.fields import Sensitive\n\n"
        "class Customer(Document):\n"
        "    name: str\n"
        "    email: Sensitive[str]\n\n"
        "    class Settings:\n"
        '        name = "customers"\n'
    )
    module_name = "nb_scenario_sensitive_customers"
    secret_email = "ana@secret.test"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.Customer)
        await mod.Customer(
            name="Ana", email=mod.Sensitive(secret_email)
        ).insert()

        # 1. Local notebook: doc, print(doc), repr(doc), [doc], and exported .ipynb mask email; .reveal() returns it
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Customers")

            c_masked = book.add_cell()
            book.set_code(
                c_masked.id,
                "doc = await Customer.find_one()\n"
                "print(doc)\n"
                "print(repr(doc))\n"
                "[doc]\n",
            )
            ran_masked = await book.run(c_masked.id)
            assert ran_masked.status == "ok", (
                ran_masked.error,
                ran_masked.note,
                ran_masked.outputs,
            )
            serialized_masked = json.dumps(ran_masked.outputs)
            assert "Ana" in serialized_masked
            assert secret_email not in serialized_masked

            exported_json = json.dumps(to_ipynb(book, stored=False))
            assert secret_email not in exported_json

            c_reveal = book.add_cell()
            book.set_code(c_reveal.id, "doc.email.reveal()")
            ran_reveal = await book.run(c_reveal.id)
            assert ran_reveal.status == "ok", (
                ran_reveal.error,
                ran_reveal.note,
                ran_reveal.outputs,
            )
            assert secret_email in json.dumps(ran_reveal.outputs)
        finally:
            await notebooks.close()

        # 2. Container mode with store_sensitive_outputs=False: taint propagates to 1+1 until restart
        monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
        models_json = describe_module(module_name)
        rights = RightsProfile(
            held={"customers": frozenset({Right.READ})},
            sensitive={"customers": True},
        )
        store = CollectionStore(notebook_db["_beanie_admin_notebooks"])
        policy = OutputPolicy(
            sensitive=lambda name: name == "customers",
            store_sensitive=False,
        )
        panel = WorkerNotebooks(
            dsn_with_database(notebook_db.name),
            notebook_db.name,
            models_json,
            rights,
            store=store,
            policy=policy,
        )
        try:
            book = panel.create("ana", "Sensitive Taint")
            c_read = book.cells[0]
            book.set_code(c_read.id, "await Customer.find().to_list()")
            ran_read = await book.run(c_read.id)
            await panel.save(book)
            assert ran_read.status == "ok", ran_read.error
            assert ran_read.unsaved is not None
            assert "store_sensitive_outputs" in ran_read.unsaved
            assert ran_read.in_store is False
            assert secret_email not in json.dumps(ran_read.outputs)

            # Cell 2: pure math 1 + 1 is tainted by cell 1 -> also unsaved and omitted from store
            c_math = book.add_cell()
            book.set_code(c_math.id, "1 + 1")
            ran_math = await book.run(c_math.id)
            await panel.save(book)
            assert ran_math.status == "ok", ran_math.error
            assert ran_math.unsaved is not None
            assert ran_math.in_store is False

            stored_before = await store.load("ana", book.id)
            assert stored_before is not None
            assert stored_before.ipynb["cells"][0]["outputs"] == []
            assert stored_before.ipynb["cells"][1]["outputs"] == []

            # Restart kernel -> taint cleared -> cell 3 computing 1 + 1 IS saved
            await book.restart()
            c_clean = book.add_cell()
            book.set_code(c_clean.id, "1 + 1")
            ran_clean = await book.run(c_clean.id)
            await panel.save(book)
            assert ran_clean.status == "ok", ran_clean.error
            assert ran_clean.unsaved is None
            assert ran_clean.in_store is True

            stored_after = await store.load("ana", book.id)
            assert stored_after is not None
            assert "2" in json.dumps(stored_after.ipynb["cells"][2]["outputs"])
        finally:
            await panel.close()


async def test_link_and_backlink_to_forbidden_collection_starts_cleanly_and_refuses_fetch_links(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-68: Allowed model with Link/BackLink to forbidden collection starts cleanly; fetch_links=True fails loudly."""
    source = (
        "from pydantic import Field\n"
        "from beanie import Document\n"
        "from beanie.fields import BackLink, Link\n\n"
        "class Owner(Document):\n"
        "    name: str\n\n"
        "    class Settings:\n"
        '        name = "owners"\n\n'
        "class Pup(Document):\n"
        "    name: str\n"
        "    owner: Link[Owner]\n\n"
        "    class Settings:\n"
        '        name = "pups"\n\n'
        "class Master(Document):\n"
        "    name: str\n"
        '    pets: list[BackLink["Pet"]] = Field(default_factory=list, json_schema_extra={"original_field": "master"})\n\n'
        "    class Settings:\n"
        '        name = "masters"\n\n'
        "class Pet(Document):\n"
        "    name: str\n"
        "    master: Link[Master]\n\n"
        "    class Settings:\n"
        '        name = "pets"\n'
    )
    module_name = "nb_scenario_forbidden_link_target"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.Owner, mod.Pup, mod.Master, mod.Pet)
        owner = await mod.Owner(name="SecretOwner").insert()
        await mod.Pup(name="Rex", owner=owner).insert()
        master = await mod.Master(name="PublicMaster").insert()
        await mod.Pet(name="SecretPet", master=master).insert()

    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    rights = RightsProfile(
        held={
            "pups": frozenset({Right.READ, Right.QUERY}),
            "masters": frozenset({Right.READ, Right.QUERY}),
        },
        sensitive={
            "pups": False,
            "owners": True,
            "masters": False,
            "pets": True,
        },
    )

    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        # 1. Worker started cleanly: allowed classes in globals, forbidden classes omitted
        done_globals = await run_worker_cell(
            parent,
            reader,
            1,
            "c1",
            '("Pup" in globals(), "Owner" in globals(), "Master" in globals(), "Pet" in globals())',
        )
        assert done_globals.params["status"] == "ok", done_globals.params
        assert (
            "(True, False, True, False)"
            in done_globals.params["outputs"][0]["text"]
        )

        # 2. Unfetched find() on allowed model succeeds without leaking forbidden data
        done_unfetched = await run_worker_cell(
            parent,
            reader,
            2,
            "c2",
            "await Pup.find().to_list()",
        )
        assert done_unfetched.params["status"] == "ok", done_unfetched.params
        serialized_unfetched = json.dumps(done_unfetched.params["outputs"])
        assert "Rex" in serialized_unfetched
        assert "SecretOwner" not in serialized_unfetched

        # 3. Pup.find(fetch_links=True).to_list() fails loudly with NotebookError(code='guard')
        done_fetch_many = await run_worker_cell(
            parent,
            reader,
            3,
            "c3",
            "await Pup.find(fetch_links=True).to_list()",
        )
        assert done_fetch_many.params["status"] == "error", (
            done_fetch_many.params
        )
        err_many = done_fetch_many.params["error"]
        assert err_many["name"] == "NotebookError"
        assert "owners" in err_many["message"]
        assert "pups" in err_many["message"]
        assert "SecretOwner" not in json.dumps(done_fetch_many.params)

        # 4. Verify beanie_code='guard', non-empty beanie_hint, and refusal across
        #    find(fetch_links=True), find_one(fetch_links=True), Link.fetch(), and BackLink fetch_links=True
        done_guarded_checks = await run_worker_cell(
            parent,
            reader,
            4,
            "c4",
            "from beanie.exceptions import NotebookError\n"
            "results = []\n"
            "for label, coro in [\n"
            '    ("find_many", Pup.find(fetch_links=True).to_list()),\n'
            '    ("find_one", Pup.find_one(fetch_links=True)),\n'
            '    ("link_fetch", (await Pup.find_one()).owner.fetch()),\n'
            '    ("backlink", Master.find(fetch_links=True).to_list()),\n'
            "]:\n"
            "    try:\n"
            "        await coro\n"
            '        results.append((label, "UNEXPECTED_PASS", "", False, ""))\n'
            "    except NotebookError as caught:\n"
            "        results.append((label, caught.beanie_code, str(caught), bool(caught.beanie_hint), caught.beanie_hint or ''))\n"
            "results\n",
        )
        assert done_guarded_checks.params["status"] == "ok", (
            done_guarded_checks.params
        )
        output_text = json.dumps(done_guarded_checks.params["outputs"])
        assert "SecretOwner" not in output_text
        assert "SecretPet" not in output_text
        assert "UNEXPECTED_PASS" not in output_text
        for label, forbidden, allowed in [
            ("find_many", "owners", "pups"),
            ("find_one", "owners", "pups"),
            ("link_fetch", "owners", "pups"),
            ("backlink", "pets", "masters"),
        ]:
            assert label in output_text
            assert forbidden in output_text
            assert allowed in output_text
        assert (
            output_text.count("'guard'") == 4
            or output_text.count('"guard"') == 4
        )
        assert "False" not in output_text


async def test_non_to_list_read_paths_succeed_under_read_only_and_taint_sensitive_kernel(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-69: count(), first_or_none(), distinct(), and async for succeed under READ and taint sensitive kernels."""
    source = (
        "from beanie import Document\n\n"
        "class PublicItem(Document):\n"
        "    name: str\n"
        "    kind: str\n\n"
        "    class Settings:\n"
        '        name = "public_items"\n\n'
        "class SecretNote(Document):\n"
        "    name: str\n"
        "    kind: str\n\n"
        "    class Settings:\n"
        '        name = "secret_notes"\n'
    )
    module_name = "nb_scenario_read_paths_taint"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.PublicItem, mod.SecretNote)
        await mod.PublicItem(name="A", kind="book").insert()
        await mod.PublicItem(name="B", kind="tool").insert()
        await mod.SecretNote(name="S1", kind="alpha").insert()
        await mod.SecretNote(name="S2", kind="beta").insert()

        monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
        models_json = describe_module(module_name)
        # Only Right.READ (NO Right.QUERY!)
        rights = RightsProfile(
            held={
                "public_items": frozenset({Right.READ}),
                "secret_notes": frozenset({Right.READ}),
            },
            sensitive={
                "public_items": False,
                "secret_notes": True,
            },
        )
        store = CollectionStore(notebook_db["_beanie_admin_notebooks"])
        policy = OutputPolicy(
            sensitive=lambda name: name == "secret_notes",
            store_sensitive=False,
        )
        panel = WorkerNotebooks(
            dsn_with_database(notebook_db.name),
            notebook_db.name,
            models_json,
            rights,
            store=store,
            policy=policy,
        )
        try:
            book = panel.create("ana", "Read Paths")

            # 1. All non-to_list() read paths (including filtered & sliced count) succeed under READ
            public_cases = [
                ("await PublicItem.find().count()", "2"),
                (
                    'await PublicItem.find(PublicItem.kind == "book").count()',
                    "1",
                ),
                ("await PublicItem.find().skip(1).limit(1).count()", "1"),
                ("await PublicItem.find().first_or_none()", "PublicItem"),
                ('sorted(await PublicItem.distinct("kind"))', "book"),
                ("[doc.name async for doc in PublicItem.find()]", "A"),
            ]
            for code, expected_snippet in public_cases:
                cell = book.add_cell()
                book.set_code(cell.id, code)
                ran = await book.run(cell.id)
                await panel.save(book)
                assert ran.status == "ok", (
                    code,
                    ran.error,
                    ran.note,
                    ran.outputs,
                )
                assert ran.reads == ("public_items",)
                assert ran.unsaved is None
                assert ran.in_store is True
                assert expected_snippet in json.dumps(ran.outputs)

            # 1b. Explicit aggregate() is STILL refused under Right.READ without Right.QUERY
            c_agg_refused = book.add_cell()
            book.set_code(
                c_agg_refused.id,
                "from beanie.exceptions import NotebookError\n"
                "refusals = []\n"
                'for pipe in [[{"$match": {}}], [{"$count": "count"}]]:\n'
                "    try:\n"
                "        await PublicItem.aggregate(pipe).to_list()\n"
                '        refusals.append(("allowed", False))\n'
                "    except NotebookError as caught:\n"
                "        refusals.append((caught.beanie_code, bool(caught.beanie_hint)))\n"
                "refusals\n",
            )
            ran_agg = await book.run(c_agg_refused.id)
            assert ran_agg.status == "ok", (ran_agg.error, ran_agg.note)
            agg_text = json.dumps(ran_agg.outputs)
            assert "allowed" not in agg_text
            assert (
                agg_text.count("'guard'") == 2
                or agg_text.count('"guard"') == 2
            )
            assert "False" not in agg_text

            # 2. Each read path (including filtered count) on SecretNote records secret_notes and taints kernel
            secret_cases = [
                "await SecretNote.find().count()",
                'await SecretNote.find(SecretNote.kind == "alpha").count()',
                "await SecretNote.find().first_or_none()",
                'sorted(await SecretNote.distinct("kind"))',
                "[doc.name async for doc in SecretNote.find()]",
            ]
            for code in secret_cases:
                await book.restart()
                c_secret = book.add_cell()
                book.set_code(c_secret.id, code)
                ran_secret = await book.run(c_secret.id)
                await panel.save(book)
                assert ran_secret.status == "ok", (
                    code,
                    ran_secret.error,
                    ran_secret.note,
                )
                assert ran_secret.reads == ("secret_notes",)
                assert ran_secret.unsaved is not None
                assert ran_secret.in_store is False

                # Subsequent pure computation cell is also unsaved because kernel is tainted
                c_math = book.add_cell()
                book.set_code(c_math.id, "1 + 1")
                ran_math = await book.run(c_math.id)
                await panel.save(book)
                assert ran_math.status == "ok", ran_math.error
                assert ran_math.unsaved is not None
                assert ran_math.in_store is False

            # 3. After kernel restart, pure computation cell IS saved again
            await book.restart()
            c_clean = book.add_cell()
            book.set_code(c_clean.id, "1 + 1")
            ran_clean = await book.run(c_clean.id)
            await panel.save(book)
            assert ran_clean.status == "ok", ran_clean.error
            assert ran_clean.unsaved is None
            assert ran_clean.in_store is True
        finally:
            await panel.close()
