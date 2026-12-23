"""Scenario tests for notebook Data & Type Matrix: state/revision, soft delete, polymorphism, links."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie._rights import Right
from beanie.notebook import _session as session_module
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol, worker
from tests.support.database import (
    dsn_with_database,
    init_on,
    scratch_database,
    server_dsn,
)
from tests.support.failpoint import failpoint, unique_app_name
from tests.support.notebook_runner import (
    LocalNotebooks,
    cell_by_column,
    container_worker,
    describe_module,
    find_table,
    local_module,
    run_worker_cell,
)

pytestmark = pytest.mark.scenario


@pytest.fixture
async def notebook_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("nb_scenario_models") as db:
        yield db


@pytest.fixture(autouse=True)
def _reset_session() -> Any:
    session_module.forget()
    yield
    session_module.forget()


async def test_state_management_and_revision_in_local_vs_container_guard(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-18: PlainNote (state=False) and TrackedNote (state=True, revision=True) in local and container."""
    source = (
        "from beanie import Document\n\n"
        "class PlainNote(Document):\n"
        "    title: str\n\n"
        "    class Settings:\n"
        '        name = "plain_notes"\n'
        "        use_state_management = False\n\n"
        "class TrackedNote(Document):\n"
        "    title: str\n\n"
        "    class Settings:\n"
        '        name = "tracked_notes"\n'
        "        use_state_management = True\n"
        "        use_revision = True\n"
    )
    module_name = "nb_scenario_state_notes"

    # Local notebook: read both, update TrackedNote, verify revision increments & stale raises RevisionIdWasChanged
    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.PlainNote, mod.TrackedNote)
        await mod.PlainNote(title="Plain").insert()
        await mod.TrackedNote(title="Draft").insert()

        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "State Check")
            c_read = book.add_cell()
            book.set_code(
                c_read.id,
                "(len(await PlainNote.find().to_list()), len(await TrackedNote.find().to_list()))",
            )
            ran = await book.run(c_read.id)
            assert ran.status == "ok", (ran.error, ran.note, ran.outputs)
            assert "(1, 1)" in ran.outputs[0]["text"]

            c_rev = book.add_cell()
            book.set_code(
                c_rev.id,
                "from beanie.exceptions import RevisionIdWasChanged\n"
                "first = await TrackedNote.find_one()\n"
                "stale = await TrackedNote.find_one()\n"
                "rev_before = first.beanie_state.revision_id\n"
                'first.title = "Updated"\n'
                "await first.save()\n"
                "rev_after = first.beanie_state.revision_id\n"
                'stale.title = "Stale"\n'
                "try:\n"
                "    await stale.save()\n"
                "    raised = False\n"
                "except RevisionIdWasChanged:\n"
                "    raised = True\n"
                "(rev_before != rev_after, raised)\n",
            )
            ran_rev = await book.run(c_rev.id)
            assert ran_rev.status == "ok", (
                ran_rev.error,
                ran_rev.note,
                ran_rev.outputs,
            )
            assert "(True, True)" in ran_rev.outputs[0]["text"]
        finally:
            await notebooks.close()

    # Container notebook: read succeeds; writes refused with NotebookError(code="guard") + hint
    rights = RightsProfile(
        held={
            "plain_notes": frozenset({Right.READ}),
            "tracked_notes": frozenset({Right.READ}),
        },
        sensitive={"plain_notes": False, "tracked_notes": False},
    )
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        done_read = await run_worker_cell(
            parent,
            reader,
            1,
            "read-both",
            "(len(await PlainNote.find().to_list()), len(await TrackedNote.find().to_list()))",
        )
        assert done_read.params["status"] == protocol.CellStatus.OK, (
            done_read.params
        )
        assert "(1, 1)" in done_read.params["outputs"][0]["text"]

        for req_id, code in (
            (2, 'await PlainNote(title="New").insert()'),
            (
                3,
                'doc = await TrackedNote.find_one(); doc.title = "Nope"; await doc.save()',
            ),
        ):
            done_write = await run_worker_cell(
                parent, reader, req_id, f"write-{req_id}", code
            )
            assert done_write.params["status"] == protocol.CellStatus.ERROR
            err = done_write.params["error"]
            assert err["name"] == "NotebookError"
            assert (
                "is not offered: this notebook is read only" in err["message"]
            )

        done_hint = await run_worker_cell(
            parent,
            reader,
            4,
            "write-hint",
            "from beanie.exceptions import NotebookError\n"
            "info = None\n"
            "try:\n"
            '    await PlainNote(title="New").insert()\n'
            "except NotebookError as caught:\n"
            "    info = (caught.beanie_code, caught.beanie_hint)\n"
            "info\n",
        )
        assert done_hint.params["status"] == protocol.CellStatus.OK, (
            done_hint.params
        )
        hint_text = done_hint.params["outputs"][0]["text"]
        assert "'guard'" in hint_text
        assert "change data with your application" in hint_text


async def test_soft_delete_default_with_deleted_and_raw_in_local_and_container(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-19: SoftDoc default find returns live only; with_deleted=True and raw() return both."""
    source = (
        "from beanie import Document\n\n"
        "class SoftDoc(Document):\n"
        "    title: str\n\n"
        "    class Settings:\n"
        '        name = "soft_docs"\n'
        "        use_soft_delete = True\n"
    )
    module_name = "nb_scenario_soft_docs"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.SoftDoc)
        await mod.SoftDoc(title="Live").insert()
        gone = await mod.SoftDoc(title="Gone").insert()
        await gone.delete()

        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Soft Delete")
            cell = book.add_cell()
            book.set_code(
                cell.id,
                "(\n"
                "    [d.title for d in await SoftDoc.find().to_list()],\n"
                "    sorted(d.title for d in await SoftDoc.find(with_deleted=True).to_list()),\n"
                '    [r["title"] for r in await SoftDoc.find().raw().to_list()],\n'
                '    sorted(r["title"] for r in await SoftDoc.find(with_deleted=True).raw().to_list()),\n'
                ")\n",
            )
            ran = await book.run(cell.id)
            assert ran.status == "ok", (ran.error, ran.note, ran.outputs)
            assert (
                "(['Live'], ['Gone', 'Live'], ['Live'], ['Gone', 'Live'])"
                in ran.outputs[0]["text"]
            )
        finally:
            await notebooks.close()

    rights = RightsProfile(
        held={"soft_docs": frozenset({Right.READ})},
        sensitive={"soft_docs": False},
    )
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        done = await run_worker_cell(
            parent,
            reader,
            1,
            "soft-check",
            "(\n"
            "    [d.title for d in await SoftDoc.find().to_list()],\n"
            "    sorted(d.title for d in await SoftDoc.find(with_deleted=True).to_list()),\n"
            '    [r["title"] for r in await SoftDoc.find().raw().to_list()],\n'
            '    sorted(r["title"] for r in await SoftDoc.find(with_deleted=True).raw().to_list()),\n'
            ")\n",
        )
        assert done.params["status"] == protocol.CellStatus.OK, done.params
        assert (
            "(['Live'], ['Gone', 'Live'], ['Live'], ['Gone', 'Live'])"
            in done.params["outputs"][0]["text"]
        )


async def test_three_level_polymorphic_hierarchy_in_local_and_container(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-20: Vehicle(is_root=True) -> Car -> ElectricCar across find, raw, and aggregate."""
    source = (
        "from beanie import Document\n\n"
        "class Vehicle(Document):\n"
        "    make: str\n\n"
        "    class Settings:\n"
        '        name = "vehicles"\n'
        "        is_root = True\n\n"
        "class Car(Vehicle):\n"
        "    doors: int = 4\n\n"
        "class ElectricCar(Car):\n"
        "    battery_kwh: int\n"
    )
    module_name = "nb_scenario_poly_vehicles"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.Vehicle, mod.Car, mod.ElectricCar)
        await mod.Vehicle(make="BikeCo").insert()
        await mod.Car(make="SedanCo", doors=4).insert()
        await mod.ElectricCar(make="VoltCo", doors=4, battery_kwh=82).insert()

        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Poly Vehicles")

            c_all = book.add_cell()
            book.set_code(
                c_all.id, "await Vehicle.find(with_children=True).to_list()"
            )
            ran_all = await book.run(c_all.id)
            assert ran_all.status == "ok", (
                ran_all.error,
                ran_all.note,
                ran_all.outputs,
            )
            table = find_table(ran_all.outputs)
            assert len(table["rows"]) == 3
            assert "battery_kwh" in table["columns"]
            # Non-electric rows have null in battery_kwh
            kinds = [
                cell_by_column(table, i, "battery_kwh")["kind"]
                for i in range(3)
            ]
            assert kinds.count("null") == 2
            assert kinds.count("int") == 1

            c_ev = book.add_cell()
            book.set_code(
                c_ev.id,
                "([type(v).__name__ for v in await ElectricCar.find().to_list()], "
                "len(await Vehicle.find(with_children=True).raw().to_list()), "
                'len(await Vehicle.find(with_children=True).aggregate([{"$group": {"_id": "$_class_id", "n": {"$sum": 1}}}]).to_list()))',
            )
            ran_ev = await book.run(c_ev.id)
            assert ran_ev.status == "ok", (
                ran_ev.error,
                ran_ev.note,
                ran_ev.outputs,
            )
            assert "(['ElectricCar'], 3, 3)" in ran_ev.outputs[0]["text"]
        finally:
            await notebooks.close()

    rights = RightsProfile(
        held={"vehicles": frozenset({Right.READ, Right.QUERY})},
        sensitive={"vehicles": False},
    )
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        done_all = await run_worker_cell(
            parent,
            reader,
            1,
            "poly-all",
            "await Vehicle.find(with_children=True).to_list()",
        )
        assert done_all.params["status"] == protocol.CellStatus.OK, (
            done_all.params
        )
        table = find_table(done_all.params["outputs"])
        assert len(table["rows"]) == 3
        assert "battery_kwh" in table["columns"]

        done_ev = await run_worker_cell(
            parent,
            reader,
            2,
            "poly-ev",
            "([type(v).__name__ for v in await ElectricCar.find().to_list()], "
            "len(await Vehicle.find(with_children=True).raw().to_list()), "
            'len(await Vehicle.find(with_children=True).aggregate([{"$group": {"_id": "$_class_id", "n": {"$sum": 1}}}]).to_list()))',
        )
        assert done_ev.params["status"] == protocol.CellStatus.OK, (
            done_ev.params
        )
        assert (
            "(['ElectricCar'], 3, 3)" in done_ev.params["outputs"][0]["text"]
        )


async def test_links_and_backlinks_for_objectid_uuid_and_int_targets(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
) -> None:
    """NB-21: Unfetched Link/BackLink and fetch_links=True for ObjectId, UUID, and int targets."""
    source = (
        "from uuid import UUID, uuid4\n"
        "from pydantic import Field\n"
        "from beanie import Document\n"
        "from beanie.fields import BackLink, Link\n\n"
        "class Owner(Document):\n"
        "    name: str\n\n"
        "    class Settings:\n"
        '        name = "link_owners"\n\n'
        "class Pup(Document):\n"
        "    name: str\n"
        "    owner: Link[Owner]\n"
        "    sitters: list[Link[Owner]] = []\n\n"
        "    class Settings:\n"
        '        name = "link_pups"\n\n'
        "class Master(Document):\n"
        "    name: str\n"
        '    companions: list[BackLink["Companion"]] = Field(default_factory=list, json_schema_extra={"original_field": "master"})\n\n'
        "    class Settings:\n"
        '        name = "link_masters"\n\n'
        "class Companion(Document):\n"
        "    name: str\n"
        "    master: Link[Master]\n\n"
        "    class Settings:\n"
        '        name = "link_companions"\n\n'
        "class UuidOwner(Document):\n"
        "    id: UUID = Field(default_factory=uuid4)\n"
        "    name: str\n\n"
        "    class Settings:\n"
        '        name = "link_uuid_owners"\n\n'
        "class UuidPup(Document):\n"
        "    name: str\n"
        "    owner: Link[UuidOwner]\n\n"
        "    class Settings:\n"
        '        name = "link_uuid_pups"\n\n'
        "class IntOwner(Document):\n"
        "    id: int\n"
        "    name: str\n\n"
        "    class Settings:\n"
        '        name = "link_int_owners"\n\n'
        "class IntPup(Document):\n"
        "    name: str\n"
        "    owner: Link[IntOwner]\n\n"
        "    class Settings:\n"
        '        name = "link_int_pups"\n'
    )
    module_name = "nb_scenario_links"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(
            notebook_db,
            mod.Owner,
            mod.Pup,
            mod.Master,
            mod.Companion,
            mod.UuidOwner,
            mod.UuidPup,
            mod.IntOwner,
            mod.IntPup,
        )
        alice = await mod.Owner(name="Alice").insert()
        bob = await mod.Owner(name="Bob").insert()
        await mod.Pup(name="Rex", owner=alice, sitters=[bob]).insert()

        master = await mod.Master(name="Mina").insert()
        await mod.Companion(name="Fido", master=master).insert()

        u_owner = await mod.UuidOwner(id=uuid4(), name="Ulla").insert()
        await mod.UuidPup(name="Ursa", owner=u_owner).insert()

        i_owner = await mod.IntOwner(id=77, name="Ivan").insert()
        await mod.IntPup(name="Iggy", owner=i_owner).insert()

        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Links Check")

            # Unfetched Link renders cleanly as a table (no crash)
            c_unfetched = book.add_cell()
            book.set_code(c_unfetched.id, "await Pup.find().to_list()")
            ran_unfetched = await book.run(c_unfetched.id)
            assert ran_unfetched.status == "ok", (
                ran_unfetched.error,
                ran_unfetched.note,
                ran_unfetched.outputs,
            )
            find_table(ran_unfetched.outputs)

            # fetch_links=True resolves ObjectId, BackLink, UUID, and int targets
            c_fetched = book.add_cell()
            book.set_code(
                c_fetched.id,
                "pups = await Pup.find(fetch_links=True).to_list()\n"
                "masters = await Master.find(fetch_links=True).to_list()\n"
                "u_pups = await UuidPup.find(fetch_links=True).to_list()\n"
                "i_pups = await IntPup.find(fetch_links=True).to_list()\n"
                "(pups[0].owner.name, [s.name for s in pups[0].sitters], "
                "[c.name for c in masters[0].companions], u_pups[0].owner.name, i_pups[0].owner.name)\n",
            )
            ran_fetched = await book.run(c_fetched.id)
            assert ran_fetched.status == "ok", (
                ran_fetched.error,
                ran_fetched.note,
                ran_fetched.outputs,
            )
            assert (
                "('Alice', ['Bob'], ['Fido'], 'Ulla', 'Ivan')"
                in ran_fetched.outputs[0]["text"]
            )

            # Pipeline count via AggregateCommand (find(fetch_links=True).count())
            assert await mod.Pup.find(fetch_links=True).count() == 1
            c_count = book.add_cell()
            book.set_code(
                c_count.id, "await Pup.find(fetch_links=True).count()"
            )
            ran_count = await book.run(c_count.id)
            assert ran_count.status == "ok", (
                ran_count.error,
                ran_count.note,
                ran_count.outputs,
            )
            assert ran_count.outputs[0]["text"] == "1"
        finally:
            await notebooks.close()


async def test_view_and_timeseries_models_in_container_worker_missing_vs_created(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-24: Missing View/TimeSeries with read-only login emits SESSION_ERROR; once created, both query cleanly."""
    source = (
        "from datetime import datetime\n"
        "from beanie import Document, View\n"
        "from beanie.settings import TimeSeriesConfig\n\n"
        "class SensorReading(Document):\n"
        "    kind: str\n"
        "    value: int\n\n"
        "    class Settings:\n"
        '        name = "sensor_readings"\n\n'
        "class SensorSummaryView(View):\n"
        "    kind: str\n"
        "    total: int\n\n"
        "    class Settings:\n"
        '        name = "sensor_summary_view"\n'
        "        source = SensorReading\n"
        "        pipeline = [\n"
        '            {"$group": {"_id": "$kind", "total": {"$sum": "$value"}}},\n'
        '            {"$project": {"_id": 0, "kind": "$_id", "total": 1}},\n'
        "        ]\n\n"
        "class MetricSample(Document):\n"
        "    ts: datetime\n"
        "    value: float\n\n"
        "    class Settings:\n"
        '        name = "metric_samples"\n'
        '        timeseries = TimeSeriesConfig(time_field="ts")\n'
    )
    module_name = "nb_scenario_view_timeseries"
    rights = RightsProfile(
        held={
            "sensor_readings": frozenset({Right.READ}),
            "sensor_summary_view": frozenset({Right.READ}),
            "metric_samples": frozenset({Right.READ}),
        },
        sensitive={
            "sensor_readings": False,
            "sensor_summary_view": False,
            "metric_samples": False,
        },
    )
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)

    # 1a. Missing View (base + time-series exist, ONLY SensorSummaryView missing) -> SESSION_ERROR
    # 1b. Missing TimeSeries (base + view exist, ONLY MetricSample missing) -> SESSION_ERROR
    async def assert_setup_code13_error(
        models_json: str,
        *,
        fail_commands: list[str],
        expected_substring: str,
    ) -> None:
        app_name = unique_app_name()
        admin_client: AsyncMongoClient[Any] = AsyncMongoClient(
            server_dsn(), appName=app_name
        )
        try:
            parent, child = socket.socketpair()
            parent.settimeout(10.0)
            task = asyncio.create_task(worker.serve(child))
            reader = parent.makefile("rb")
            try:
                ready = protocol.decode(
                    await asyncio.to_thread(reader.readline)
                )
                assert ready.method == protocol.Method.READY

                async with failpoint(
                    admin_client,
                    data={
                        "failCommands": fail_commands,
                        "errorCode": 13,
                    },
                ):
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
                                protocol.Method.SESSION_MODELS,
                                {"models": models_json},
                            )
                        )
                    )
                    base_uri = dsn_with_database(notebook_db.name)
                    sep = "&" if "?" in base_uri else "?"
                    parent.sendall(
                        protocol.encode(
                            protocol.notification(
                                protocol.Method.SESSION_LOGIN,
                                {"uri": f"{base_uri}{sep}appName={app_name}"},
                            )
                        )
                    )
                    # Probe cell so a worker that silently skipped View emits CELL_DONE instead of hanging
                    parent.sendall(
                        protocol.encode(
                            protocol.request(
                                1,
                                protocol.Method.CELL_RUN,
                                {
                                    "id": "c0",
                                    "code": '"SensorSummaryView" in globals()',
                                },
                            )
                        )
                    )
                    msg = protocol.decode(
                        await asyncio.to_thread(reader.readline)
                    )
                    assert msg.method == protocol.Method.SESSION_ERROR, msg
                    assert expected_substring in msg.params["text"]
            finally:
                reader.close()
                parent.close()
                child.close()
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        finally:
            await admin_client.close()

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        models_json = describe_module(module_name)

        # 1a: Create SensorReading + MetricSample, leaving ONLY SensorSummaryView missing
        await init_on(notebook_db, mod.SensorReading, mod.MetricSample)
        await assert_setup_code13_error(
            models_json,
            fail_commands=["create"],
            expected_substring="a time series or a view of your models does not exist yet in this database",
        )

        # 1b: Create SensorSummaryView and drop metric_samples, leaving ONLY MetricSample missing
        await init_on(notebook_db, mod.SensorReading, mod.SensorSummaryView)
        await notebook_db.drop_collection("metric_samples")
        await assert_setup_code13_error(
            models_json,
            fail_commands=["create"],
            expected_substring="a time series or a view of your models does not exist yet in this database",
        )

        # 1c: listCollections denied (code 13) with View/TimeSeries models -> falls back to generic code-13 error
        await assert_setup_code13_error(
            models_json,
            fail_commands=["listCollections"],
            expected_substring="the database refused a command of the setup (code 13)",
        )

        # 2. Now create both view and time-series in DB, seed data, and query both cleanly in container worker
        await init_on(
            notebook_db,
            mod.SensorReading,
            mod.SensorSummaryView,
            mod.MetricSample,
        )
        await mod.SensorReading(kind="temp", value=12).insert()
        await mod.SensorReading(kind="temp", value=8).insert()
        await mod.MetricSample(
            ts=datetime(2026, 12, 1, 10, 0, tzinfo=UTC), value=42.5
        ).insert()

    # 1d: listCollections denied (code 13) when module has NO View or TimeSeries models -> generic code-13 error
    plain_module = "nb_scenario_plain_only_code13"
    plain_source = (
        "from beanie import Document\n\n"
        "class PlainSensor(Document):\n"
        "    kind: str\n\n"
        "    class Settings:\n"
        '        name = "sensor_readings"\n'
    )
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", plain_module)
    with local_module(tmp_path, plain_module, plain_source):
        plain_json = describe_module(plain_module)
        await assert_setup_code13_error(
            plain_json,
            fail_commands=["listCollections"],
            expected_substring="the database refused a command of the setup (code 13)",
        )
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)

    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        done_view = await run_worker_cell(
            parent,
            reader,
            1,
            "c1",
            "await SensorSummaryView.find().to_list()",
        )
        assert done_view.params["status"] == "ok", done_view.params
        assert done_view.params["reads"] == ["sensor_summary_view"]
        view_table = find_table(done_view.params["outputs"])
        assert cell_by_column(view_table, 0, "kind")["text"] == "temp"
        assert cell_by_column(view_table, 0, "total")["text"] == "20"

        done_ts = await run_worker_cell(
            parent,
            reader,
            2,
            "c2",
            "await MetricSample.find().to_list()",
        )
        assert done_ts.params["status"] == "ok", done_ts.params
        assert done_ts.params["reads"] == ["metric_samples"]
        ts_table = find_table(done_ts.params["outputs"])
        assert cell_by_column(ts_table, 0, "value")["text"] == "42.5"
