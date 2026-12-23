"""Scenario tests for local Admin notebook cold start, output storage, retention, and export/import round-trips."""

from __future__ import annotations

import importlib
import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, open_admin_client
from tests.support.database import init_on, server_dsn
from tests.support.notebook_runner import (
    remove_sys_path,
    use_local_notebooks,
    with_sys_path,
    write_importable_module,
)

pytestmark = pytest.mark.scenario

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
DAY_SECONDS = 86400.0

NOTE_MODULE_SOURCE = (
    "from beanie import Document\n"
    "from pymongo import ASCENDING, IndexModel\n"
    "\n"
    "class Note(Document):\n"
    "    title: str\n"
    "\n"
    "    class Settings:\n"
    '        name = "notes"\n'
    '        indexes = [IndexModel([("title", ASCENDING)], name="idx_title")]\n'
)

PET_MODULE_SOURCE = (
    "from beanie import Document\n"
    "\n"
    "class Pet(Document):\n"
    "    name: str\n"
    "    age: int = 1\n"
    "\n"
    "    class Settings:\n"
    '        name = "pets"\n'
)


@pytest.fixture
def note_model(tmp_path: Path) -> Iterator[type[Any]]:
    module_name = "nb_scenario_cold_notes"
    write_importable_module(tmp_path, module_name, NOTE_MODULE_SOURCE)
    added = with_sys_path(tmp_path)
    try:
        mod = importlib.import_module(module_name)
        yield mod.Note
    finally:
        remove_sys_path(added, [module_name])


@pytest.fixture
def pet_model(tmp_path: Path) -> Iterator[type[Any]]:
    module_name = "nb_scenario_lifecycle_pets"
    write_importable_module(tmp_path, module_name, PET_MODULE_SOURCE)
    added = with_sys_path(tmp_path)
    try:
        mod = importlib.import_module(module_name)
        yield mod.Pet
    finally:
        remove_sys_path(added, [module_name])


def _extract_cell_ids(html: str) -> list[str]:
    return re.findall(r'id="cell-([^"]+)"', html)


async def test_cold_start_empty_database_opens_notebook_and_runs_query_without_creating_indexes(
    scratch_db: AsyncDatabase[Any],
    note_model: type[Any],
    tmp_path: Path,
) -> None:
    """NB-01: Fresh empty DB, default RunMode.LOCAL AdminConfig, GET /notebook -> redirect -> run cell."""
    await init_on(scratch_db, note_model, skip_indexes=True)
    assert await scratch_db.list_collection_names() == []

    cfg = AdminConfig(
        key=KEY,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path / "books"),
    )
    async with open_admin_client(
        config=cfg,
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=[note_model],
    ) as client:
        use_local_notebooks(client.app)

        landing = await client.get("/notebook")
        assert landing.status_code == 303
        location = landing.headers["location"]
        assert location.startswith("/notebook/")
        book_id = location.rsplit("/", 1)[-1]

        page = await client.get(location)
        assert page.status_code == 200
        assert "Ready in every cell" in page.text
        assert "client" in page.text
        assert "chart" in page.text

        cell_ids = _extract_cell_ids(page.text)
        assert len(cell_ids) == 1
        first_cell = cell_ids[0]

        run_reply = await client.post(
            f"/notebook/{book_id}/cells/{first_cell}/run",
            data={"code": "await Note.find().to_list()"},
            headers=TOKEN,
        )
        assert run_reply.status_code == 200
        assert "[]" in run_reply.text

    collections = await scratch_db.list_collection_names()
    assert "notes" not in collections
    user_collections = [
        c for c in collections if not c.startswith("_beanie_admin")
    ]
    assert user_collections == []


async def test_local_output_storage_policy_toggle_and_retention_expiry(
    scratch_db: AsyncDatabase[Any],
    pet_model: type[Any],
    tmp_path: Path,
) -> None:
    """NB-09: Local output storage policy, toggle off, and retention expiry."""
    await init_on(scratch_db, pet_model)
    folder = tmp_path / "books"
    opts = {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [pet_model],
    }

    # 1. Default store_sensitive_outputs=False -> live output shows "result not saved", disk omits outputs
    cfg_default = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(folder),
    )
    async with open_admin_client(config=cfg_default, **opts) as client:
        use_local_notebooks(client.app)
        created = await client.post(
            "/notebook",
            data={"title": "Payments", "code": "'paid: 12'"},
            headers=TOKEN,
        )
        assert created.status_code == 303
        book_url = created.headers["location"]
        book_id = book_url.rsplit("/", 1)[-1]
        page = await client.get(book_url)
        cell_id = _extract_cell_ids(page.text)[0]

        run_reply = await client.post(
            f"/notebook/{book_id}/cells/{cell_id}/run",
            data={"code": "'paid: 12'"},
            headers=TOKEN,
        )
        assert run_reply.status_code == 200
        assert "paid: 12" in run_reply.text
        assert "result not saved" in run_reply.text

    disk_files = list(folder.glob("*.ipynb"))
    assert len(disk_files) == 1
    disk_data = json.loads(disk_files[0].read_text(encoding="utf-8"))
    assert disk_data["cells"][0]["outputs"] == []

    # 2. Enable store_sensitive_outputs=True -> output persists across panel restart
    cfg_persist = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(folder),
        store_sensitive_outputs=True,
    )
    async with open_admin_client(config=cfg_persist, **opts) as client:
        use_local_notebooks(client.app)
        run_reply = await client.post(
            f"/notebook/{book_id}/cells/{cell_id}/run",
            data={"code": "'paid: 12'"},
            headers=TOKEN,
        )
        assert run_reply.status_code == 200
        assert "paid: 12" in run_reply.text
        assert "result not saved" not in run_reply.text

    disk_data = json.loads(disk_files[0].read_text(encoding="utf-8"))
    assert "paid: 12" in json.dumps(disk_data["cells"][0]["outputs"])

    # Restart panel and reload page -> persisted output still shown
    async with open_admin_client(config=cfg_persist, **opts) as client:
        use_local_notebooks(client.app)
        reloaded = await client.get(f"/notebook/{book_id}")
        assert reloaded.status_code == 200
        assert "paid: 12" in reloaded.text

        # 3. Uncheck "Save the results of the cells" -> clears stored output
        toggle = await client.post(
            f"/notebook/{book_id}/output",
            data={},
            headers=TOKEN,
        )
        assert toggle.status_code == 303

        run_after_toggle = await client.post(
            f"/notebook/{book_id}/cells/{cell_id}/run",
            data={"code": "'paid: 12'"},
            headers=TOKEN,
        )
        assert run_after_toggle.status_code == 200
        assert "paid: 12" in run_after_toggle.text

    disk_data = json.loads(disk_files[0].read_text(encoding="utf-8"))
    assert disk_data["cells"][0]["outputs"] == []

    # 4. Re-enable keep_output, write an 8-day-old output timestamp, open with output_retention_days=7
    async with open_admin_client(config=cfg_persist, **opts) as client:
        use_local_notebooks(client.app)
        await client.post(
            f"/notebook/{book_id}/output",
            data={"keep": "on"},
            headers=TOKEN,
        )
        await client.post(
            f"/notebook/{book_id}/cells/{cell_id}/run",
            data={"code": "'paid: 12'"},
            headers=TOKEN,
        )

    disk_data = json.loads(disk_files[0].read_text(encoding="utf-8"))
    eight_days_ago = time.time() - (8 * DAY_SECONDS)
    disk_data["cells"][0]["metadata"]["beanie"]["saved_at"] = eight_days_ago
    disk_files[0].write_text(json.dumps(disk_data), encoding="utf-8")

    cfg_retention = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(folder),
        store_sensitive_outputs=True,
        output_retention_days=7,
    )
    async with open_admin_client(config=cfg_retention, **opts) as client:
        use_local_notebooks(client.app)
        expired_page = await client.get(f"/notebook/{book_id}")
        assert expired_page.status_code == 200
        assert "result removed: it was older than 7 days" in expired_page.text
        # Code remains intact in the textarea, while rendered output div is absent
        assert "&#39;paid: 12&#39;" in expired_page.text
        assert "nb-out-text" not in expired_page.text


async def test_export_and_import_round_trip_preserves_cells_and_outputs(
    scratch_db: AsyncDatabase[Any],
    pet_model: type[Any],
    tmp_path: Path,
) -> None:
    """NB-10: Export .ipynb with code, markdown, table, chart, stream, error -> import back -> run cell."""
    await init_on(scratch_db, pet_model)
    await pet_model(name="Milo", age=3).insert()
    await pet_model(name="Luna", age=5).insert()

    cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path / "books"),
        store_sensitive_outputs=True,
    )
    opts = {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [pet_model],
    }

    async with open_admin_client(config=cfg, **opts) as client:
        use_local_notebooks(client.app)

        created = await client.post(
            "/notebook",
            data={"title": "Pet Report", "code": "await Pet.find().to_list()"},
            headers=TOKEN,
        )
        assert created.status_code == 303
        orig_url = created.headers["location"]
        orig_id = orig_url.rsplit("/", 1)[-1]

        # Add markdown cell, chart+stream cell, and error cell
        await client.post(
            f"/notebook/{orig_id}/cells",
            data={"kind": "text"},
            headers=TOKEN,
        )
        await client.post(
            f"/notebook/{orig_id}/cells",
            data={"kind": "code"},
            headers=TOKEN,
        )
        await client.post(
            f"/notebook/{orig_id}/cells",
            data={"kind": "code"},
            headers=TOKEN,
        )

        page = await client.get(orig_url)
        cell_ids = _extract_cell_ids(page.text)
        assert len(cell_ids) == 4
        table_cid, text_cid, chart_cid, error_cid = cell_ids

        # Run table cell
        r_table = await client.post(
            f"/notebook/{orig_id}/cells/{table_cid}/run",
            data={"code": "await Pet.find().to_list()"},
            headers=TOKEN,
        )
        assert r_table.status_code == 200
        assert "Milo" in r_table.text

        # Save markdown cell
        r_text = await client.post(
            f"/notebook/{orig_id}/cells/{text_cid}/code",
            data={"code": "# Summary\nTwo pets in DB."},
            headers=TOKEN,
        )
        assert r_text.status_code == 204

        # Run stream + chart cell
        r_chart = await client.post(
            f"/notebook/{orig_id}/cells/{chart_cid}/run",
            data={
                "code": "print('drawing chart')\nchart.bar({'Milo': 3, 'Luna': 5})"
            },
            headers=TOKEN,
        )
        assert r_chart.status_code == 200
        assert "drawing chart" in r_chart.text
        assert 'data-beanie-chart="bar"' in r_chart.text

        # Run error cell
        r_err = await client.post(
            f"/notebook/{orig_id}/cells/{error_cid}/run",
            data={"code": "1 / 0"},
            headers=TOKEN,
        )
        assert r_err.status_code == 200
        assert "ZeroDivisionError" in r_err.text

        # Export .ipynb
        exported = await client.get(f"/notebook/{orig_id}/export.ipynb")
        assert exported.status_code == 200
        raw_ipynb = exported.content
        parsed = json.loads(raw_ipynb.decode("utf-8"))
        assert parsed["nbformat"] == 4
        # Export includes export note and setup cell ahead of the 4 user cells
        assert len(parsed["cells"]) == 6
        assert any(
            "setup()" in "".join(c.get("source", [])) for c in parsed["cells"]
        )

        # Import back via POST /notebook/import
        imported = await client.post(
            "/notebook/import",
            files={
                "file": ("pet-report.ipynb", raw_ipynb, "application/json")
            },
            headers=TOKEN,
        )
        assert imported.status_code == 303
        new_url = imported.headers["location"]
        new_id = new_url.split("?", 1)[0].rsplit("/", 1)[-1]
        assert new_id != orig_id

        new_page = await client.get(new_url)
        assert new_page.status_code == 200
        imported_cell_ids = _extract_cell_ids(new_page.text)
        # Export note and setup cell are stripped; 4 original cells preserved
        assert len(imported_cell_ids) == 4
        assert "# Summary" in new_page.text
        assert "Milo" in new_page.text
        assert "drawing chart" in new_page.text
        assert 'data-beanie-chart="bar"' in new_page.text
        assert "ZeroDivisionError" in new_page.text

        # Original notebook is untouched
        orig_after = await client.get(orig_url)
        assert orig_after.status_code == 200
        assert len(_extract_cell_ids(orig_after.text)) == 4

        # Run an imported code cell cleanly
        rerun = await client.post(
            f"/notebook/{new_id}/cells/{imported_cell_ids[0]}/run",
            data={"code": "len(await Pet.find().to_list())"},
            headers=TOKEN,
        )
        assert rerun.status_code == 200
        assert "2" in rerun.text
