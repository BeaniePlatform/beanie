"""Feature tests for admin notebook pages, cell runs, edit log, persistence, outputs, and flash notices."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib
import json
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import AdminSettingsError, NotebookError
from beanie.notebook import NotebookLimits
from beanie.platform.access import Mode, RunMode
from beanie.platform.access._audited import describe_error
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._notebook_pages import notices, say
from beanie.platform.admin._notebook_setup import _notebook_store
from beanie.platform.admin._notebook_store import CollectionStore, FileStore
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, SERVER_SECRET, with_edit_log_in_database
from tests.support.database import init_on, server_dsn
from tests.support.notebook_runner import (
    fine_login,
    remove_sys_path,
    use_local_notebooks,
    with_sys_path,
    write_importable_module,
)
from tests.support.process import REPOSITORY
from tests.support.servers import LOCALHOST, closed_dsn, closed_port

pytestmark = pytest.mark.feature


@pytest.fixture
def make_client(make_client: Callable[..., Any]) -> Callable[..., Any]:
    """The panels of this module keep their edit log in the database."""
    return with_edit_log_in_database(make_client)


TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
ADMIN_SRC = REPOSITORY / "beanie" / "platform" / "admin"
FEEDERS = (
    "_notebooks.py",
    "_notebook_store.py",
    "_notebook_ipynb.py",
    "_notebook_setup.py",
    "_notebook_rights.py",
    "_notebook_container.py",
)
ERROR_CALLS = {"NotebookError", "NotebookBusyError"}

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

BOOK_ROUTES = [
    ("get", "/notebook/{n}", {}),
    ("post", "/notebook/{n}/delete", {}),
    ("post", "/notebook/{n}/cells", {}),
    ("post", "/notebook/{n}/cells/c1/delete", {}),
    ("post", "/notebook/{n}/cells/c1/code", {"code": "1"}),
    ("post", "/notebook/{n}/cells/c1/run", {"code": "1"}),
    ("post", "/notebook/{n}/stop", {}),
    ("post", "/notebook/{n}/restart", {}),
    ("get", "/notebook/{n}/export.ipynb", {}),
]


@pytest.fixture
def pet_model(tmp_path: Path) -> Iterator[type[Any]]:
    name = "nb_pages_pets"
    write_importable_module(tmp_path, name, PET_MODULE_SOURCE)
    added = with_sys_path(tmp_path)
    try:
        mod = importlib.import_module(name)
        yield mod.Pet
    finally:
        remove_sys_path(added, [name])


@pytest.fixture
async def options(
    scratch_db: AsyncDatabase[Any], pet_model: type[Any]
) -> dict[str, Any]:
    await init_on(scratch_db, pet_model)
    return {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [pet_model],
    }


def _local_config(**updates: Any) -> AdminConfig:
    return AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        **updates,
    )


def _folder_config(folder: Path, **updates: Any) -> AdminConfig:
    return _local_config(notebook_folder=str(folder), **updates)


async def _open_local(
    make_client: Any,
    options: dict[str, Any],
    config: AdminConfig | None = None,
    *,
    login_check: Any = fine_login,
) -> Any:
    client = await make_client(config or _local_config(), **options)
    if client.app.state.admin.notebooks is not None:
        use_local_notebooks(client.app, login_check=login_check)
    return client


async def _new_notebook(client: Any) -> str:
    response = await client.post("/notebook", headers=TOKEN)
    assert response.status_code == 303
    return response.headers["location"].rsplit("/", 1)[1]


def _cell_url(notebook: str, cell: str, action: str) -> str:
    return f"/notebook/{notebook}/cells/{cell}/{action}"


async def _run_code(
    client: Any,
    notebook: str,
    code: str,
    cell: str = "c1",
    headers: dict[str, str] | None = None,
) -> Any:
    return await client.post(
        _cell_url(notebook, cell, "run"),
        data={"code": code},
        headers=TOKEN if headers is None else headers,
    )


async def _run_once(client: Any, code: str) -> tuple[str, Any]:
    notebook = await _new_notebook(client)
    ran = await _run_code(client, notebook, code)
    return notebook, ran


# ---------------------------------------------------------------- local mode


async def test_the_notebook_is_on_in_the_local_mode_with_a_warning(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    opened = await client.get("/notebook")
    page = await client.get(opened.headers["location"])
    assert page.status_code == 200
    assert "code execution with the rights of the panel" in page.text
    assert "is not listed there" in page.text
    assert "written to the edit log before the code starts" in page.text
    index = await client.get("/")
    assert 'href="/notebook"' in index.text


async def test_a_notebook_can_start_with_a_title_and_code(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    made = await client.post(
        "/notebook",
        data={"title": "Analysis of pets", "code": "rows = 1 + 1"},
        headers=TOKEN,
    )
    assert made.status_code == 303
    page = await client.get(made.headers["location"])
    assert "Analysis of pets" in page.text
    assert "rows = 1 + 1" in page.text


async def test_a_notebook_page_has_a_cell_and_a_cell_runs(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    page = await client.get(f"/notebook/{notebook}")
    assert page.status_code == 200
    assert 'name="code"' in page.text
    without_completions = re.sub(r'data-completions="[^"]*"', "", page.text)
    assert "Pet" in without_completions
    assert "their names show here after the first cell runs" not in page.text
    assert "(bar, barh, line, area, scatter, histogram, heatmap)" in page.text
    ran = await _run_code(client, notebook, "6 * 7")
    assert ran.status_code == 200
    assert '<pre class="nb-pre mono">42</pre>' in ran.text
    assert "<html" not in ran.text
    again = await client.get(f"/notebook/{notebook}")
    assert "42" in again.text
    assert "6 * 7" in again.text
    assert "Pet" in again.text


async def test_notebook_ready_models_and_completions_exclude_main_models(
    scratch_db: AsyncDatabase[Any],
    make_client: Any,
    pet_model: type[Any],
) -> None:
    import html as html_lib

    from beanie import Document
    from beanie.platform.access._policy import Policy

    class MainOnlyItem(Document):
        __module__ = "__main__"
        title: str

    await init_on(scratch_db, pet_model, MainOnlyItem, skip_indexes=True)
    opts = {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [pet_model, MainOnlyItem],
    }
    client = await _open_local(make_client, opts)
    notebook = await _new_notebook(client)
    page = await client.get(f"/notebook/{notebook}")
    assert page.status_code == 200

    # Ready in every cell shows Pet before any cell runs, lists all 7 chart functions,
    # omits MainOnlyItem from ready models, and shows the __main__ skipped note.
    drawer = page.text.split('id="nb-reference-drawer"')[1].split(
        "</details>"
    )[0]
    ready_block = drawer.split('class="nb-ready mono"')[1].split("</div>")[0]
    assert "Pet" in ready_block
    assert "MainOnlyItem" not in ready_block
    assert (
        "(bar, barh, line, area, scatter, histogram, heatmap)" in ready_block
    )
    assert "Skipped __main__ models" in drawer
    assert "MainOnlyItem" in drawer
    assert "their names show here after the first cell runs" not in drawer

    # Autocomplete payload includes Pet and NEVER includes MainOnlyItem.
    match = re.search(r'data-completions="([^"]+)"', page.text)
    assert match is not None
    completions = json.loads(html_lib.unescape(match.group(1)))
    assert "Pet" in completions["models"]
    assert "MainOnlyItem" not in completions["models"]

    # Policy filtering: a role/policy that cannot read `pets` does not see Pet.
    from beanie._rights_patterns import Name
    from beanie.platform.admin._notebook_models import (
        notebook_models,
        skipped_main_models,
    )
    from beanie.platform.admin._notebook_pages import notebook_completions

    denied_policy = Policy(
        mode=Mode.FULL,
        collections_deny=(Name("pets"), Name("MainOnlyItem")),
    )
    assert (
        notebook_models(
            client.app.state.admin, policy=denied_policy, importable_only=True
        )
        == []
    )
    assert (
        skipped_main_models(client.app.state.admin, policy=denied_policy) == []
    )
    denied_completions = notebook_completions(
        client.app.state.admin, denied_policy
    )
    assert "Pet" not in denied_completions["models"]
    assert "MainOnlyItem" not in denied_completions["models"]


async def test_what_a_cell_prints_is_escaped(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    code = (
        "print('<img src=x onerror=alert(1)>')\n"
        "chart.bar({'<script>x</script>': 1}, title='<b>t</b>')\n"
        "[{'<i>k</i>': '<u>v</u>'}]"
    )
    ran = await _run_code(client, notebook, code)
    assert ran.status_code == 200
    for raw in ("<img", "<script>", "<b>t", "<i>k", "<u>v"):
        assert raw not in ran.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in ran.text
    assert "&lt;script&gt;x&lt;/script&gt;" in ran.text


async def test_charts_numbers_tables_and_errors_render_in_cell(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)

    charts = await _run_code(
        client,
        notebook,
        "chart.line([1, 3, 2])\nchart.hist([1, 2, 2, 3], bins=2)\n"
        "chart.bar({'DE': 1482300, 'FR': 0.25})",
    )
    assert 'data-beanie-chart="line"' in charts.text
    assert 'data-beanie-chart="histogram"' in charts.text
    assert 'data-beanie-chart="bar"' in charts.text
    assert "<td>1482300.00</td>" in charts.text
    assert "1,482" not in charts.text
    assert "0.25" in charts.text
    assert "e+06" not in charts.text

    table = await _run_code(client, notebook, "[{'a': 1}, {'a': 2}]")
    assert "list[dict]" in table.text
    assert "2 items" in table.text

    failed = await _run_code(client, notebook, "1 / 0")
    assert failed.status_code == 200
    assert "ZeroDivisionError" in failed.text


async def test_a_change_needs_the_csrf_token(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    assert (await client.post("/notebook")).status_code == 403
    ran = await _run_code(client, notebook, "1", headers={})
    assert ran.status_code == 403


async def test_cells_can_be_added_saved_and_deleted(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    added = await client.post(
        f"/notebook/{notebook}/cells", data={"after": "c1"}, headers=TOKEN
    )
    assert added.status_code == 303
    page = await client.get(f"/notebook/{notebook}")
    assert 'id="cell-c2"' in page.text
    saved = await client.post(
        _cell_url(notebook, "c2", "code"),
        data={"code": "kept = 1"},
        headers=TOKEN,
    )
    assert saved.status_code == 204
    assert "kept = 1" in (await client.get(f"/notebook/{notebook}")).text
    gone = await client.post(
        _cell_url(notebook, "c2", "delete"), headers=TOKEN
    )
    assert gone.status_code == 303
    assert (
        'id="cell-c2"' not in (await client.get(f"/notebook/{notebook}")).text
    )


async def test_sidebar_main_menu_and_first_visit_behavior(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    home = await client.get("/")
    assert 'id="side2"' not in home.text

    first = await client.get("/notebook")
    assert first.status_code == 303
    book = first.headers["location"]
    assert book.startswith("/notebook/")
    assert (await client.get(book)).status_code == 200

    again = await client.get("/notebook")
    assert again.status_code == 200
    assert f'href="{book}"' in again.text

    second = (
        (
            await client.post(
                "/notebook", data={"title": "Customer cleanup"}, headers=TOKEN
            )
        )
        .headers["location"]
        .rsplit("/", 1)[1]
    )
    page = await client.get(book)
    assert "Ready in every cell" in page.text
    assert "Customer cleanup" in page.text
    assert f'href="/notebook/{second}"' in page.text
    assert "+ New notebook" in page.text
    assert "Python 3." in page.text
    assert "kernel" in page.text
    assert 'id="run-all"' in page.text
    assert "+ Code" in page.text
    assert "+ Text" in page.text
    assert 'aria-label="Collections"' in page.text
    assert 'class="nav-title">Collections<' in page.text
    assert 'id="side2"' not in page.text
    assert 'id="nb-reference-drawer"' in page.text


async def test_a_text_cell_is_written_exported_and_never_run(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    added = await client.post(
        f"/notebook/{notebook}/cells",
        data={"after": "c1", "kind": "text"},
        headers=TOKEN,
    )
    assert added.status_code == 303
    saved = await client.post(
        _cell_url(notebook, "c2", "code"),
        data={"code": "Revenue per country"},
        headers=TOKEN,
    )
    assert saved.status_code == 204
    page = await client.get(f"/notebook/{notebook}")
    assert 'id="cell-c2"' in page.text
    assert "Revenue per country" in page.text
    assert 'class="nb-cell nb-text-cell"' in page.text
    ran = await _run_code(client, notebook, "x = 1", cell="c2")
    assert ran.status_code == 400
    assert "written, not run" in ran.text
    body = json.loads(
        (await client.get(f"/notebook/{notebook}/export.ipynb")).text
    )
    kinds = [c["cell_type"] for c in body["cells"]]
    assert kinds == ["markdown", "code", "code", "markdown"]
    assert "".join(body["cells"][3]["source"]) == "Revenue per country"


async def test_stop_restart_export_and_delete(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    await _run_code(client, notebook, "kept = 1\nprint('hi')")

    exported = await client.get(f"/notebook/{notebook}/export.ipynb")
    assert exported.status_code == 200
    assert "attachment" in exported.headers["content-disposition"]
    assert ".ipynb" in exported.headers["content-disposition"]
    body = json.loads(exported.text)
    assert body["nbformat"] == 4
    assert any("print('hi')" in "".join(c["source"]) for c in body["cells"])

    stop = await client.post(f"/notebook/{notebook}/stop", headers=TOKEN)
    assert stop.status_code == 303
    restart = await client.post(f"/notebook/{notebook}/restart", headers=TOKEN)
    assert restart.status_code == 303
    ran = await _run_code(client, notebook, "kept")
    assert "NameError" in ran.text

    gone = await client.post(f"/notebook/{notebook}/delete", headers=TOKEN)
    assert gone.status_code == 303
    assert (await client.get(f"/notebook/{notebook}")).status_code == 404


async def test_notebook_off_modes_connection_and_shared_mode_refusal(
    make_client: Any, options: dict[str, Any]
) -> None:
    off = await make_client(
        AdminConfig(key=KEY, notebook=NotebookMode.OFF), **options
    )
    page = await off.get("/notebook")
    assert page.status_code == 403
    assert "notebook = &#34;off&#34;" in page.text
    assert 'href="/notebook"' not in (await off.get("/")).text
    assert (await off.post("/notebook", headers=TOKEN)).status_code == 403

    for mode in (Mode.READ_ONLY, Mode.NO_DELETE):
        mode_client = await make_client(_local_config(mode=mode), **options)
        assert (await mode_client.get("/notebook")).status_code in (200, 303)

    default_client = await make_client(AdminConfig(key=KEY), **options)
    assert (await default_client.get("/notebook")).status_code in (200, 303)

    local_only = await make_client(
        AdminConfig(key=KEY, notebook=NotebookMode.LOCAL), **options
    )
    assert local_only.app.state.admin.notebooks is not None

    no_uri_opts = {k: v for k, v in options.items() if k != "uri"}
    no_conn = await make_client(
        AdminConfig(key=KEY, notebook=NotebookMode.LOCAL), **no_uri_opts
    )
    no_conn_page = await no_conn.get("/notebook")
    assert no_conn_page.status_code == 403
    assert "connection" in no_conn_page.text


@pytest.mark.parametrize("run", [RunMode.SERVER, RunMode.EMBEDDED])
async def test_the_local_notebook_never_starts_in_a_shared_mode(
    make_client: Any, options: dict[str, Any], run: RunMode
) -> None:
    config = AdminConfig(
        key=KEY,
        run=run,
        secret=SERVER_SECRET,
        secure_cookies=True,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
    )
    with pytest.raises(AdminSettingsError) as raised:
        await make_client(config, signed_in=False, **options)
    text = str(raised.value)
    assert "only for the local run mode" in text
    assert "notebook = container" in text


async def test_a_bad_login_is_refused_at_every_start_of_the_process(
    make_client: Any, options: dict[str, Any]
) -> None:
    problems = ["the notebook login may change data or settings: insert"]

    async def check(uri: str) -> str | None:
        await asyncio.sleep(0)
        return problems.pop(0) if problems else None

    client = await _open_local(make_client, options, login_check=check)
    notebook = await _new_notebook(client)
    first = await _run_code(client, notebook, "1 + 1")
    assert "not safe" in first.text
    assert "insert" in first.text
    second = await _run_code(client, notebook, "1 + 1")
    assert "not safe" not in second.text


async def test_a_cell_that_blocks_is_ended_at_the_timeout(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(
        make_client, options, _local_config(notebook_timeout=1.5)
    )
    notebook = await _new_notebook(client)
    ran = await _run_code(client, notebook, "import time\ntime.sleep(60)")
    assert ran.status_code == 200
    assert "longer than 1.5 seconds" in ran.text


async def test_a_cell_that_crashes_the_process_is_reported(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    ran = await _run_code(client, notebook, "import os\nos._exit(1)")
    assert ran.status_code == 200
    assert "process ended" in ran.text
    assert "2" in (await _run_code(client, notebook, "1 + 1")).text


# ------------------------------------------------------------- the edit log


async def test_every_run_is_logged_before_code_starts_and_failures_record_status(
    make_client: Any, options: dict[str, Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await _open_local(make_client, options)
    code = (
        "await Pet.beanie_model.database().raw['_beanie_admin_journal'].count_documents("
        "{'action': 'notebook.run', 'status': 'pending'})"
    )
    notebook, ran = await _run_once(client, code)
    assert ran.status_code == 200
    assert ">1</pre>" in ran.text
    entries = [
        e
        async for e in scratch_db[journal_collection("_beanie_admin")].find(
            {"action": "notebook.run"}
        )
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["status"] == "done"
    assert (
        entry["detail"]["sha256"] == hashlib.sha256(code.encode()).hexdigest()
    )
    assert "code" not in entry["detail"]
    assert entry["detail"]["notebook"] == notebook

    await _run_once(client, "1 / 0")
    failed = await scratch_db[journal_collection("_beanie_admin")].find_one(
        {"action": "notebook.run", "status": "failed"}
    )
    assert failed is not None


async def test_a_run_is_refused_when_the_log_cannot_be_written(
    make_client: Any, options: dict[str, Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    await scratch_db[journal_collection("_beanie_admin")].create_index(
        "detail.cell", unique=True, partialFilterExpression={"security": False}
    )
    await scratch_db[journal_collection("_beanie_admin")].insert_one(
        {"security": False, "detail": {"cell": "c1"}}
    )
    ran = await _run_code(client, notebook, "1")
    assert ran.status_code == 200
    assert "nothing was changed" in ran.text or "edit log" in ran.text
    assert 'class="code mono">1<' not in ran.text


# ----------------------------------------------------- routes, busy, errors


@pytest.mark.parametrize(
    "method, path, data",
    BOOK_ROUTES,
    ids=[f"{m}-{p.split('{n}')[1] or '/'}" for m, p, _ in BOOK_ROUTES],
)
async def test_a_notebook_that_does_not_exist_is_a_404_on_every_route(
    make_client: Any,
    options: dict[str, Any],
    method: str,
    path: str,
    data: dict[str, str],
) -> None:
    client = await _open_local(make_client, options)
    url = path.format(n="no-such-notebook")
    reply = (
        await client.get(url)
        if method == "get"
        else await client.post(url, data=data, headers=TOKEN)
    )
    assert reply.status_code == 404
    assert "There is no such notebook" in reply.text


async def test_busy_kernel_blocks_delete_with_flash_busy_and_refuses_second_run(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    page = await client.get(f"/notebook/{notebook}")
    first_cell = page.text.split("/cells/")[1].split("/")[0]
    assert "kernel" in page.text
    slow = asyncio.create_task(
        _run_code(
            client,
            notebook,
            "import asyncio\nawait asyncio.sleep(5)",
            cell=first_cell,
        )
    )
    try:
        busy = page
        for _ in range(200):
            busy = await client.get(f"/notebook/{notebook}")
            if "kernel busy" in busy.text:
                break
            await asyncio.sleep(0.1)
        assert "kernel busy" in busy.text
        removed = await client.post(
            _cell_url(notebook, first_cell, "delete"), headers=TOKEN
        )
        assert removed.status_code == 303
        assert "flash=busy" in removed.headers["location"]
        again = await _run_code(client, notebook, "1", cell=first_cell)
        assert again.status_code in (400, 409)
    finally:
        await client.post(f"/notebook/{notebook}/stop", headers=TOKEN)
        await slow


async def test_a_cell_that_does_not_exist_is_refused_in_words(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    written = await client.post(
        _cell_url(notebook, "nope", "code"), data={"code": "1"}, headers=TOKEN
    )
    assert written.status_code == 400
    assert "no such cell" in written.text
    ran = await _run_code(client, notebook, "1", cell="nope")
    assert ran.status_code == 400
    assert "no such cell" in ran.text


async def test_notebook_cell_errors_return_plain_text_not_html(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    written = await client.post(
        _cell_url(notebook, "nope", "code"), data={"code": "1"}, headers=TOKEN
    )
    assert written.status_code == 400
    assert written.headers["content-type"].startswith("text/plain")
    assert "there is no such cell" in written.text
    assert "Reload the notebook" in written.text

    ran = await _run_code(client, notebook, "1", cell="nope")
    assert ran.status_code == 400
    assert ran.headers["content-type"].startswith("text/plain")
    assert "there is no such cell" in ran.text
    assert "Reload the notebook" in ran.text

    added = await client.post(
        f"/notebook/{notebook}/cells",
        data={"kind": "text"},
        headers=TOKEN,
    )
    assert added.status_code == 303
    ran_text = await _run_code(client, notebook, "1", cell="c2")
    assert ran_text.status_code == 400
    assert ran_text.headers["content-type"].startswith("text/plain")
    assert ran_text.text == "a text cell is written, not run"

    slow = asyncio.create_task(
        _run_code(
            client,
            notebook,
            "import asyncio\nawait asyncio.sleep(5)",
            cell="c1",
        )
    )
    try:
        for _ in range(200):
            page = await client.get(f"/notebook/{notebook}")
            if "kernel busy" in page.text:
                break
            await asyncio.sleep(0.1)
        again = await _run_code(client, notebook, "1", cell="c1")
        assert again.status_code == 409
        assert again.headers["content-type"].startswith("text/plain")
        assert "another cell of this notebook is running" in again.text
        assert "Wait for the other cell, or stop it." in again.text
    finally:
        await client.post(f"/notebook/{notebook}/stop", headers=TOKEN)
        await slow


async def test_notebook_run_returns_plain_text_503_when_database_unreachable(
    make_client: Any, options: dict[str, Any]
) -> None:
    unreachable = {
        **options,
        "uri": closed_dsn(options["database_name"], timeout_ms=200),
    }
    client = await _open_local(
        make_client,
        unreachable,
        _local_config(connect_timeout_ms=200),
    )
    notebook = await _new_notebook(client)
    ran = await _run_code(client, notebook, "1 + 1", cell="c1")
    assert ran.status_code == 503
    assert ran.headers["content-type"].startswith("text/plain")
    assert ran.text == "the database cannot be reached"


def test_admin_message_scrubs_uris_keys_and_truncates() -> None:
    scheme = "mongodb" + "://"
    err = NotebookError(
        f"cannot reach {scheme}u:p@host/db with sk-1234567890abcdefghij",
        hint="Check the settings.",
    )
    text = describe_error(err)
    assert "u:p" not in text
    assert "sk-1234567890abcdefghij" not in text
    assert (
        text == "cannot reach <redacted-uri> with [key]. Check the settings."
    )

    long_text = describe_error(NotebookError("z" * 2000, hint="Shorten it."))
    assert len(long_text) == 500
    assert long_text == "z" * 497 + "..."


async def test_too_many_cells_and_notebooks_report_exact_flash_codes(
    make_client: Any, options: dict[str, Any]
) -> None:
    one_book = await _open_local(
        make_client,
        options,
        _local_config(notebook_limits=NotebookLimits(max_notebooks=1)),
    )
    await _new_notebook(one_book)
    again = await one_book.post("/notebook", headers=TOKEN)
    assert again.status_code == 303
    assert "flash=notebooks" in again.headers["location"]

    one_cell = await _open_local(
        make_client,
        options,
        _local_config(notebook_limits=NotebookLimits(max_cells=1)),
    )
    book = await _new_notebook(one_cell)
    added = await one_cell.post(
        f"/notebook/{book}/cells", data={"after": "c1"}, headers=TOKEN
    )
    assert added.status_code == 303
    assert "flash=cells" in added.headers["location"]


# ------------------------------------------------- persistence & outputs


async def test_notebook_files_survive_restart_and_delete_stays_gone(
    make_client: Any, options: dict[str, Any], tmp_path: Path
) -> None:
    folder = tmp_path / "books"
    first = await _open_local(make_client, options, _folder_config(folder))
    notebook = await _new_notebook(first)
    saved = await first.post(
        _cell_url(notebook, "c1", "code"),
        data={"code": "answer = 42"},
        headers=TOKEN,
    )
    assert saved.status_code == 204
    (path,) = list(folder.rglob("*.ipynb"))
    assert json.loads(path.read_text(encoding="utf-8"))["cells"][0][
        "source"
    ] == ["answer = 42"]

    await first.post(
        f"/notebook/{notebook}/cells", data={"after": "c1"}, headers=TOKEN
    )
    assert len(json.loads(path.read_text(encoding="utf-8"))["cells"]) == 2
    await first.post(_cell_url(notebook, "c2", "delete"), headers=TOKEN)
    assert len(json.loads(path.read_text(encoding="utf-8"))["cells"]) == 1

    second = await _open_local(make_client, options, _folder_config(folder))
    page = await second.get(f"/notebook/{notebook}")
    assert page.status_code == 200
    assert "answer = 42" in page.text

    deleted = await second.post(f"/notebook/{notebook}/delete", headers=TOKEN)
    assert deleted.status_code == 303
    assert list(folder.rglob("*.ipynb")) == []
    third = await _open_local(make_client, options, _folder_config(folder))
    assert (await third.get(f"/notebook/{notebook}")).status_code == 404


async def test_default_folder_writes_into_home_folder(
    make_client: Any, options: dict[str, Any], tmp_path: Path
) -> None:
    client = await _open_local(make_client, options)
    await _new_notebook(client)
    found = list(
        (tmp_path / "home" / ".beanie" / "notebooks").rglob("*.ipynb")
    )
    assert len(found) == 1


async def test_conflict_on_external_change_and_reload_shows_other_change(
    make_client: Any, options: dict[str, Any], tmp_path: Path
) -> None:
    folder = tmp_path / "books"
    client = await _open_local(make_client, options, _folder_config(folder))
    notebook = await _new_notebook(client)
    (path,) = list(folder.rglob("*.ipynb"))
    other = json.loads(path.read_text(encoding="utf-8"))
    other["cells"][0]["source"] = ["from elsewhere"]
    other["metadata"]["beanie"]["revision"] = 9
    path.write_text(json.dumps(other), encoding="utf-8")

    added = await client.post(
        f"/notebook/{notebook}/cells", data={"after": "c1"}, headers=TOKEN
    )
    assert added.status_code == 303
    assert "flash=conflict" in added.headers["location"]

    page = await client.get(f"/notebook/{notebook}")
    assert "from elsewhere" in page.text
    saved = await client.post(
        _cell_url(notebook, "c1", "code"),
        data={"code": "after the reload"},
        headers=TOKEN,
    )
    assert saved.status_code == 204


async def test_unreadable_notebook_file_is_listed_and_can_be_deleted(
    make_client: Any, options: dict[str, Any], tmp_path: Path
) -> None:
    folder = tmp_path / "books"
    client = await _open_local(make_client, options, _folder_config(folder))
    good = await _new_notebook(client)
    (path,) = list(folder.rglob("*.ipynb"))
    broken = path.parent / "brokenone.ipynb"
    broken.write_text("{ no", encoding="utf-8")

    page = await client.get("/notebook", params={"flash": "x"})
    assert page.status_code == 200
    assert "brokenone" in page.text
    assert "cannot be read" in page.text
    deleted = await client.post("/notebook/brokenone/delete", headers=TOKEN)
    assert deleted.status_code == 303
    assert not broken.exists()
    assert (await client.get(f"/notebook/{good}")).status_code == 200


async def test_store_selection_for_shared_vs_local_and_unreachable_database(
    scratch_db: AsyncDatabase[Any],
) -> None:
    async def ensure_ok(request: Any) -> object:
        await asyncio.sleep(0)
        return object()

    state = SimpleNamespace(ensure=ensure_ok, database=scratch_db)
    shared = _notebook_store(state, AdminConfig(key=KEY, run=RunMode.SERVER))
    assert isinstance(shared, CollectionStore)
    await shared.save(
        "ana", "nb1", "A", {"nbformat": 4, "cells": []}, revision=None
    )
    cards = scratch_db["_beanie_admin_notebooks"]
    assert await cards.count_documents({"owner": "ana"}) == 1
    local = _notebook_store(state, AdminConfig(key=KEY))
    assert isinstance(local, FileStore)

    async def ensure_none(request: Any) -> None:
        await asyncio.sleep(0)
        return None

    offline = SimpleNamespace(ensure=ensure_none, database=None)
    offline_store = _notebook_store(
        offline, AdminConfig(key=KEY, run=RunMode.SERVER)
    )
    with pytest.raises(NotebookError) as caught:
        await offline_store.list_of("ana")
    assert caught.value.beanie_code == "database"
    assert caught.value.beanie_hint


async def test_local_cell_output_storage_policy_switch_and_role_hiding(
    make_client: Any, options: dict[str, Any], tmp_path: Path
) -> None:
    default_folder = tmp_path / "default_books"
    default_client = await _open_local(
        make_client, options, _folder_config(default_folder)
    )
    nb_default = await _new_notebook(default_client)
    ran_default = await _run_code(
        default_client, nb_default, "'paid: ' + str(6 * 2)"
    )
    assert ran_default.status_code == 200
    assert "paid: 12" in ran_default.text
    assert "result not saved" in ran_default.text
    (default_path,) = list(default_folder.rglob("*.ipynb"))
    default_text = default_path.read_text(encoding="utf-8")
    assert "paid: 12" not in default_text
    assert "'paid: ' + str(6 * 2)" in default_text

    allowed_folder = tmp_path / "allowed_books"
    allowed_cfg = _folder_config(allowed_folder, store_sensitive_outputs=True)
    allowed_client = await _open_local(make_client, options, allowed_cfg)
    nb_allowed = await _new_notebook(allowed_client)
    ran_allowed = await _run_code(
        allowed_client, nb_allowed, "'paid: ' + str(6 * 2)"
    )
    assert "result not saved" not in ran_allowed.text
    (allowed_path,) = list(allowed_folder.rglob("*.ipynb"))
    assert "paid: 12" in allowed_path.read_text(encoding="utf-8")

    restarted = await _open_local(make_client, options, allowed_cfg)
    page = await restarted.get(f"/notebook/{nb_allowed}")
    assert "paid: 12" in page.text
    assert "Save the results of the cells" in page.text
    assert 'name="keep" value="on" checked' in page.text

    data = json.loads(allowed_path.read_text(encoding="utf-8"))
    marks = data["cells"][0]["metadata"].setdefault("beanie", {})
    marks["reads"] = ["pets"]
    allowed_path.write_text(json.dumps(data), encoding="utf-8")

    can_read = await _open_local(make_client, options, allowed_cfg)
    assert "paid: 12" in (await can_read.get(f"/notebook/{nb_allowed}")).text

    denied = await _open_local(
        make_client,
        options,
        allowed_cfg.model_copy(update={"exclude_names": ("pets",)}),
    )
    hidden_page = await denied.get(f"/notebook/{nb_allowed}")
    assert "paid: 12" not in hidden_page.text
    assert "your role cannot read pets any more" in hidden_page.text
    assert "paid: 12" in allowed_path.read_text(encoding="utf-8")

    off = await restarted.post(
        f"/notebook/{nb_allowed}/output", data={}, headers=TOKEN
    )
    assert off.status_code == 303
    await _run_code(restarted, nb_allowed, "'paid: ' + str(6 * 2)")
    assert "paid: 12" not in allowed_path.read_text(encoding="utf-8")
    after_off = await _open_local(make_client, options, allowed_cfg)
    assert (
        'value="on" checked'
        not in (await after_off.get(f"/notebook/{nb_allowed}")).text
    )


async def test_the_retention_setting_reaches_the_notebooks(
    make_client: Any, options: dict[str, Any], tmp_path: Path
) -> None:
    kept = await make_client(
        _folder_config(tmp_path / "books", output_retention_days=7), **options
    )
    assert kept.app.state.admin.notebooks._retention == 7
    plain = await make_client(_folder_config(tmp_path / "more"), **options)
    assert plain.app.state.admin.notebooks._retention is None


async def test_container_notebooks_honor_output_retention_days(
    make_client: Any, options: dict[str, Any], tmp_path: Path
) -> None:
    """ContainerNotebooks built via _set_up_container honors output_retention_days and default None."""
    runner_token = "r" * 32
    gateway_token = "g" * 32
    runner_url = f"http://{LOCALHOST}:{closed_port()}"

    def _container_config(folder: Path, **updates: Any) -> AdminConfig:
        return AdminConfig(
            key=KEY,
            notebook=NotebookMode.CONTAINER,
            notebook_folder=str(folder),
            notebook_image="own",
            notebook_runner=runner_url,
            notebook_runner_token=runner_token,
            notebook_gateway=f"{LOCALHOST}:{closed_port()}",
            notebook_gateway_token=gateway_token,
            **updates,
        )

    old_saved_at = time.time() - 10 * 86400
    old_ipynb: dict[str, Any] = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {"beanie": {"keep_output": True}},
        "cells": [
            {
                "id": "c1",
                "cell_type": "code",
                "source": ["1 + 1"],
                "execution_count": 1,
                "outputs": [
                    {
                        "output_type": "execute_result",
                        "execution_count": 1,
                        "data": {"text/plain": ["paid: 12"]},
                        "metadata": {},
                    }
                ],
                "metadata": {
                    "beanie": {
                        "status": "ok",
                        "reads": ["orders"],
                        "saved_at": old_saved_at,
                    }
                },
            }
        ],
    }

    kept_dir = tmp_path / "container_kept"
    plain_dir = tmp_path / "container_plain"
    await FileStore(kept_dir).save(
        None, "book-old", "Old", old_ipynb, revision=None
    )
    await FileStore(plain_dir).save(
        None, "book-old", "Old", old_ipynb, revision=None
    )

    kept = await make_client(
        _container_config(kept_dir, output_retention_days=7), **options
    )
    kept_books = kept.app.state.admin.notebooks
    assert kept_books._retention == 7
    await kept_books.load_owner(None)
    expired_book = kept_books.of(None)[0]
    assert expired_book.cells[0].outputs == []
    assert expired_book.cells[0].unsaved is not None
    assert "7 days" in expired_book.cells[0].unsaved
    assert "output_retention_days" in expired_book.cells[0].unsaved
    stored_after = await FileStore(kept_dir).load(None, "book-old")
    assert stored_after is not None
    assert "paid: 12" not in json.dumps(
        stored_after.ipynb["cells"][0]["outputs"]
    )

    plain = await make_client(_container_config(plain_dir), **options)
    plain_books = plain.app.state.admin.notebooks
    assert plain_books._retention is None
    await plain_books.load_owner(None)
    unexpired_book = plain_books.of(None)[0]
    assert unexpired_book.cells[0].outputs
    assert unexpired_book.cells[0].unsaved is None
    stored_plain = await FileStore(plain_dir).load(None, "book-old")
    assert stored_plain is not None
    assert "paid: 12" in json.dumps(stored_plain.ipynb["cells"][0]["outputs"])


# --------------------------------------------------------- flash texts


def _codes_in(path: Path) -> set[str]:
    codes: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", getattr(node.func, "attr", None))
        if name in ERROR_CALLS:
            given = list(node.args[1:2]) + [
                k.value for k in node.keywords if k.arg == "code"
            ]
            if not given:
                given = [ast.Constant("error")]
            for code in given:
                if isinstance(code, ast.Constant) and isinstance(
                    code.value, str
                ):
                    codes.add(code.value)
        for keyword in node.keywords:
            if (
                keyword.arg == "flash"
                and isinstance(keyword.value, ast.Constant)
                and isinstance(keyword.value.value, str)
            ):
                codes.add(keyword.value.value)
    return codes


def test_the_scan_finds_the_known_flash_codes() -> None:
    found: set[str] = set()
    for name in (*FEEDERS, "_notebook_pages.py"):
        found |= _codes_in(ADMIN_SRC / name)
    assert {"notebooks", "cells", "busy", "conflict", "format"} <= found


@pytest.mark.parametrize("name", [*FEEDERS, "_notebook_pages.py"])
def test_every_flash_code_of_a_module_has_a_notice_text(name: str) -> None:
    texts = notices(NotebookLimits())
    missing = sorted(_codes_in(ADMIN_SRC / name) - set(texts))
    assert missing == []


def test_every_notice_text_is_non_empty_and_say_returns_it() -> None:
    limits = NotebookLimits()
    for code, text in notices(limits).items():
        assert text.strip(), code
        assert say(code, limits) == text


async def test_a_new_notebook_with_a_cell_over_the_limit_says_why(
    make_client: Any, options: dict[str, Any]
) -> None:
    limits = NotebookLimits(max_code=10)
    client = await _open_local(
        make_client, options, _local_config(notebook_limits=limits)
    )
    sent = await client.post(
        "/notebook", data={"code": "x" * 11}, headers=TOKEN
    )
    assert sent.status_code == 303
    code = sent.headers["location"].split("flash=")[1].split("&")[0]
    assert say(code, limits), code


async def test_notebook_pages_advertise_client_without_stale_db_and_every_ready_name_works(
    make_client: Any, options: dict[str, Any]
) -> None:
    client = await _open_local(make_client, options)
    notebook = await _new_notebook(client)
    page = await client.get(f"/notebook/{notebook}")
    assert page.status_code == 200
    assert "Ready in every cell" in page.text
    ready_start = page.text.index('class="nb-ready mono"')
    ready_end = page.text.index("</div>", ready_start)
    ready_block = page.text[ready_start:ready_end]
    assert "db" not in ready_block
    assert "the database" not in ready_block
    assert "client" in ready_block
    assert "chart" in ready_block
    assert "agg" in ready_block

    list_page = await client.get("/notebook")
    assert list_page.status_code == 200
    assert "<code>db</code>" not in list_page.text
    assert "<code>client</code>" in list_page.text

    ran = await _run_code(
        client,
        notebook,
        "('agg' in globals(), 'chart' in globals(), 'client' in globals(), 'Pet' in globals())",
    )
    assert ran.status_code == 200
    assert "NameError" not in ran.text
    assert "(True, True, True, True)" in ran.text
