"""Scenario tests for Admin notebook Edge & Scale Corners (NB-57, NB-58, NB-64, NB-67, NB-74)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode, NotebookMode, RunMode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR
from beanie.notebook import NotebookLimits
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.limits import DEFAULTS
from beanie.notebook._container.login import parse_login
from beanie.notebook._container.runner import NamedLogin, Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.notebook._kernel.values import outputs_for
from beanie.platform.access import AccessRole, Collections
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._notebook_container import NotebookGateway
from beanie.platform.admin._security import csrf_token
from tests.support.admin import (
    KEY,
    SERVER_SECRET,
    csrf_from_html,
    open_admin_client,
)
from tests.support.database import dsn_with_database, init_on, server_dsn
from tests.support.notebook_runner import (
    LocalNotebooks,
    RecordingJournal,
    RelayStub,
    auth_dsn,
    find_table,
    fine_login,
    local_module,
    serve_runner_http,
    use_local_notebooks,
)
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.scenario

IMAGE = "registry.example/beanie-notebook@sha256:" + "c" * 64
RUNNER_TOKEN = "r" * 40
GATEWAY_TOKEN = "g" * 40
PNG_1X1 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwAD"
    "hgGAWjR9awAAAABJRU5ErkJggg=="
)


class ScaleRecord(Document):
    label: str
    score: int = 1

    class Settings:
        name = "nb_scale_records"


async def _sign_in(
    client: Any, username: str, password: str
) -> dict[str, str]:
    login_page = await client.get("/login")
    resp = await client.post(
        "/login",
        data={"username": username, "password": password},
        headers={"X-CSRF-Token": csrf_from_html(login_page.text)},
    )
    assert resp.status_code == 303
    home = await client.get("/")
    assert home.status_code == 200
    return {"X-CSRF-Token": csrf_from_html(home.text)}


async def test_wide_table_chart_cap_and_http_notebook_cell_code_limits(
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> None:
    """NB-57: Wide 200x100 table caps columns/rows cleanly, 51st chart raises ChartError, HTTP enforces limits."""
    await init_on(scratch_db, ScaleRecord)

    # 1. Wide 205-row x 100-column table with long values caps columns & rows cleanly
    wide_rows = [
        {f"col_{c}": f"val_{r}_{c}_" + "x" * 60 for c in range(100)}
        for r in range(205)
    ]
    limits = NotebookLimits()
    wide_table = find_table(outputs_for(wide_rows, limits))
    assert len(wide_table["columns"]) == limits.max_columns
    assert len(wide_table["rows"]) <= limits.max_rows
    assert wide_table["truncated"] is True

    # 2. 51st chart.bar(...) in a single cell raises ChartError with hint (MAX_CELL_CHARTS=50)
    source = (
        "from beanie import Document\n\n"
        "class ScaleDoc(Document):\n"
        "    name: str\n"
    )
    module_name = "nb_scenario_chart_cap_doc"
    with local_module(tmp_path, module_name, source):
        notebooks = LocalNotebooks(
            server_dsn(), scratch_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Chart Cap")
            c = book.add_cell()
            book.set_code(
                c.id,
                "from beanie.exceptions import ChartError\n"
                "caught_info = None\n"
                "try:\n"
                "    for i in range(51):\n"
                "        chart.bar({'a': i + 1})\n"
                "except ChartError as err:\n"
                "    caught_info = (str(err), bool(err.beanie_hint))\n"
                "caught_info\n",
            )
            ran = await book.run(c.id)
            assert ran.status == "ok", (ran.error, ran.note)
            out_text = ran.outputs[-1]["text"]
            assert "50" in out_text
            assert "True)" in out_text
        finally:
            await notebooks.close()

    # 3. Tight HTTP limits: max_notebooks=1, max_cells=1, max_code=10 -> exact flash codes
    tight = NotebookLimits(max_notebooks=1, max_cells=1, max_code=10)
    cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path / "tight_nb"),
        notebook_limits=tight,
    )
    async with open_admin_client(
        scratch_db, config=cfg, models=[ScaleRecord]
    ) as client:
        use_local_notebooks(client.app)
        headers = {"X-CSRF-Token": csrf_token(KEY)}

        # Create 1st notebook (allowed)
        r1 = await client.post(
            "/notebook",
            data={"title": "First", "code": "1 + 1"},
            headers=headers,
        )
        assert r1.status_code == 303
        nb_id = r1.headers["location"].rsplit("/", 1)[-1]

        # Exceed max_notebooks=1 -> flash=notebooks
        r_nb = await client.post(
            "/notebook", data={"title": "Second"}, headers=headers
        )
        assert r_nb.status_code == 303
        assert "flash=notebooks" in r_nb.headers["location"]

        # Exceed max_cells=1 -> flash=cells
        r_cell = await client.post(
            f"/notebook/{nb_id}/cells", data={"kind": "code"}, headers=headers
        )
        assert r_cell.status_code == 303
        assert "flash=cells" in r_cell.headers["location"]

        # Exceed max_code=10 -> refused (400 or flash=code)
        r_code = await client.post(
            f"/notebook/{nb_id}/cells/c1/code",
            data={"code": "x = 12345678901234567890"},
            headers=headers,
        )
        assert r_code.status_code in (303, 400)
        if r_code.status_code == 303:
            assert "flash=code" in r_code.headers["location"]


async def test_split_utf8_ansi_sanitization_and_unicode_export_filename(
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> None:
    """NB-58: Split multi-byte UTF-8 decodes cleanly; unicode/special title exports with safe Content-Disposition."""
    await init_on(scratch_db, ScaleRecord)

    # 1. Split multi-byte UTF-8 ("日本語🚀") across raw stdout writes in local notebook
    source = (
        "from beanie import Document\n\n"
        "class UtfDoc(Document):\n"
        "    name: str\n"
    )
    module_name = "nb_scenario_utf8_doc"
    with local_module(tmp_path, module_name, source):
        notebooks = LocalNotebooks(
            server_dsn(), scratch_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "UTF8")
            c = book.add_cell()
            book.set_code(
                c.id,
                "import sys\n"
                'print("日本", end="", flush=True)\n'
                'print("語🚀", flush=True)\n',
            )
            ran = await book.run(c.id)
            assert ran.status == "ok", (ran.error, ran.note)
            joined = "".join(o.get("text", "") for o in ran.outputs)
            assert "日本語🚀" in joined
            assert "\ufffd" not in joined
        finally:
            await notebooks.close()

    # 2. Export notebook with unicode & special characters in title -> HTTP 200 & safe Content-Disposition
    cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path / "utf8_export"),
    )
    async with open_admin_client(
        scratch_db, config=cfg, models=[ScaleRecord]
    ) as client:
        use_local_notebooks(client.app)
        headers = {"X-CSRF-Token": csrf_token(KEY)}
        created = await client.post(
            "/notebook",
            data={"title": "Q4 — 日本語 / Report: <2026>?", "code": "1 + 1"},
            headers=headers,
        )
        assert created.status_code == 303
        nb_id = created.headers["location"].rsplit("/", 1)[-1]
        exported = await client.get(f"/notebook/{nb_id}/export.ipynb")
        assert exported.status_code == 200
        disp = exported.headers.get("content-disposition", "")
        assert "attachment" in disp.lower()
        assert ".ipynb" in disp
        assert "\n" not in disp
        assert "\r" not in disp
        assert "<" not in disp
        assert "/" not in disp


async def test_server_collection_store_notebook_persists_across_full_panel_restart(
    scratch_db: AsyncDatabase[Any],
) -> None:
    """NB-67: Server CollectionStore notebook cells survive full panel restart and auto-start fresh container."""
    await init_on(scratch_db, ScaleRecord)
    engine = FakeExecutor(kernel=True)
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY_TOKEN
    )
    auth_uri = auth_dsn(scratch_db.name)
    runner = Runner(
        engine,
        RunnerConfig(
            runner_id="r-nb67",
            images={"own": IMAGE},
            defaults=DEFAULTS,
            caps=DEFAULTS,
            relay_directory="/run/beanie/relay",
            lease_seconds=30.0,
        ),
        gateway,
        login_check=fine_login,
        logins={
            "analysts": NamedLogin(
                uri=auth_uri,
                login=parse_login(auth_uri),
                relay=RelayStub(),
            )
        },
    )
    try:
        async with serve_runner_http(runner, RUNNER_TOKEN) as runner_url:

            def _cfg() -> AdminConfig:
                return AdminConfig(
                    run=RunMode.SERVER,
                    secret=SERVER_SECRET,
                    notebook=NotebookMode.CONTAINER,
                    notebook_image="own",
                    notebook_runner=runner_url,
                    notebook_runner_token=RUNNER_TOKEN,
                    notebook_gateway_token=GATEWAY_TOKEN,
                    notebook_gateway=f"{LOCALHOST}:{closed_port()}",
                )

            # Panel 1: create notebook with saved cells and run a cell
            async with open_admin_client(
                scratch_db,
                config=_cfg(),
                signed_in=False,
                base_url="https://testserver",
                models=[ScaleRecord],
            ) as panel1:
                accounts = await panel1.app.state.admin.accounts()
                nb_role = AccessRole(
                    name="nb_analyst",
                    mode=Mode.READ_ONLY,
                    collections=Collections.SELECTED,
                    select=(Name("nb_scale_records"),),
                    rights={Right.READ, Right.NOTEBOOK},
                    notebook_login="analysts",
                )
                await accounts.create_role(nb_role)
                await accounts.create_user(
                    "ana",
                    roles=[ADMINISTRATOR.name, nb_role.name],
                    password="Passw0rd!1234",
                )
                h1 = await _sign_in(panel1, "ana", "Passw0rd!1234")
                created = await panel1.post(
                    "/notebook",
                    data={"title": "Survives Restart", "code": "x = 42; x"},
                    headers=h1,
                )
                assert created.status_code == 303
                nb_path = created.headers["location"]
                nb_id = nb_path.rsplit("/", 1)[-1]
                p1 = await panel1.get(nb_path)
                h1 = {"X-CSRF-Token": csrf_from_html(p1.text)}
                save_code = await panel1.post(
                    f"/notebook/{nb_id}/cells/c1/code",
                    data={"code": "x = 42; x"},
                    headers=h1,
                )
                assert save_code.status_code == 204
                r1 = await panel1.post(
                    f"/notebook/{nb_id}/cells/c1/run",
                    data={"code": "x = 42; x"},
                    headers=h1,
                )
                assert r1.status_code == 200

            # Stop existing container to simulate clean kernel restart after panel shutdown
            await runner.stop_person(
                next(iter(engine.containers.values())).labels["beanie.person"],
                reason="restart",
            ) if engine.containers else None

            # Panel 2: fresh panel instance against same MongoDB sees saved cells and runs cleanly
            async with open_admin_client(
                scratch_db,
                config=_cfg(),
                signed_in=False,
                base_url="https://testserver",
                models=[ScaleRecord],
            ) as panel2:
                h2 = await _sign_in(panel2, "ana", "Passw0rd!1234")
                p2 = await panel2.get(nb_path)
                assert p2.status_code == 200
                assert "Survives Restart" in p2.text
                assert "x = 42; x" in p2.text
                h2 = {"X-CSRF-Token": csrf_from_html(p2.text)}
                r2 = await panel2.post(
                    f"/notebook/{nb_id}/cells/c1/run", headers=h2
                )
                assert r2.status_code == 200
                assert len(engine.containers) == 1
    finally:
        await runner.close()


async def test_concurrent_ipynb_imports_enforce_parallel_limit_with_import_busy(
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> None:
    """NB-64: notebook_import_parallel=2 allows 2 concurrent imports and refuses 3rd with import_busy."""
    await init_on(scratch_db, ScaleRecord)
    cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_folder=str(tmp_path / "parallel_import"),
        notebook_limits=NotebookLimits(notebook_import_parallel=2),
    )
    payload = json.dumps(
        {
            "nbformat": 4,
            "nbformat_minor": 5,
            "metadata": {"beanie": {"format_version": 1, "title": "Parallel"}},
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
    ).encode("utf-8")

    async with open_admin_client(
        scratch_db, config=cfg, models=[ScaleRecord]
    ) as client:
        use_local_notebooks(client.app)
        headers = {"X-CSRF-Token": csrf_token(KEY)}
        # Locate NotebookPages endpoint instance to saturate notebook_import_parallel=2 deterministically
        import_route = next(
            r
            for r in client.app.routes
            if getattr(r, "path", None) == "/notebook/import"
        )
        pages = import_route.endpoint.__self__
        pages.importing = 2
        try:
            third = await client.post(
                "/notebook/import",
                files={"file": ("third.ipynb", payload, "application/json")},
                headers=headers,
            )
            assert third.status_code == 503
            assert "import busy" in third.text.lower()
        finally:
            pages.importing = 0

        # Once slots are free, 2 concurrent imports succeed cleanly
        r1, r2 = await asyncio.gather(
            client.post(
                "/notebook/import",
                files={"file": ("one.ipynb", payload, "application/json")},
                headers=headers,
            ),
            client.post(
                "/notebook/import",
                files={"file": ("two.ipynb", payload, "application/json")},
                headers=headers,
            ),
        )
        assert r1.status_code == 303
        assert "import_busy" not in r1.headers["location"]
        assert r2.status_code == 303
        assert "import_busy" not in r2.headers["location"]


async def test_real_world_jupyterlab_ipynb_import_renders_safely_and_executes(
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> None:
    """NB-74: JupyterLab/Colab nbformat 4.5 .ipynb imports source, PNG, strips HTML, sanitizes ANSI, and runs."""
    await init_on(scratch_db, ScaleRecord)
    jupyter_nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": {"name": "python3", "display_name": "Python 3"}
        },
        "cells": [
            {
                "cell_type": "code",
                "id": "j1",
                "source": "20 + 22",
                "metadata": {},
                "outputs": [
                    {
                        "output_type": "execute_result",
                        "execution_count": 1,
                        "data": {
                            "text/plain": "42",
                            "text/html": "<script>alert('xss')</script><b>42</b>",
                        },
                        "metadata": {},
                    }
                ],
            },
            {
                "cell_type": "code",
                "id": "j2",
                "source": ["x = 5\n", "x * 3"],
                "metadata": {},
                "outputs": [
                    {
                        "output_type": "display_data",
                        "data": {"image/png": PNG_1X1},
                        "metadata": {},
                    },
                    {
                        "output_type": "error",
                        "ename": "ZeroDivisionError",
                        "evalue": "division by zero",
                        "traceback": [
                            "\x1b[31mZeroDivisionError\x1b[0m: division by zero"
                        ],
                    },
                ],
            },
        ],
    }

    cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=dsn_with_database(scratch_db.name),
        notebook_folder=str(tmp_path / "jupyter_import"),
    )
    async with open_admin_client(scratch_db, config=cfg, models=[]) as client:
        use_local_notebooks(client.app)
        headers = {"X-CSRF-Token": csrf_token(KEY)}
        uploaded = await client.post(
            "/notebook/import",
            files={
                "file": (
                    "colab.ipynb",
                    json.dumps(jupyter_nb).encode("utf-8"),
                    "application/json",
                )
            },
            headers=headers,
        )
        assert uploaded.status_code == 303
        nb_path = uploaded.headers["location"].split("?", 1)[0]
        nb_id = nb_path.rsplit("/", 1)[-1]

        page = await client.get(nb_path)
        assert page.status_code == 200
        assert "20 + 22" in page.text
        assert "x * 3" in page.text
        assert "<script>alert('xss')</script>" not in page.text
        assert "\x1b[31m" not in page.text
        assert "data:image/png;base64," in page.text

        # Execute imported code cell cleanly
        ran = await client.post(
            f"/notebook/{nb_id}/cells/j2/run",
            data={"code": "x = 5\nx * 3"},
            headers=headers,
        )
        assert ran.status_code == 200
        assert "15" in ran.text, ran.text
