"""Feature tests for NotebookLimits defaults, bounds, TOML config, panel enforcement, and process propagation."""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import click
import pytest
from pydantic import ValidationError
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._cells import describe
from beanie.exceptions import NotebookError
from beanie.executors._admin_server import (
    CONFIG_SPEC,
    LIMIT_NAMES,
    _notebook_limits,
)
from beanie.executors._config import read_config
from beanie.notebook import NotebookLimits
from beanie.notebook._kernel import values
from beanie.notebook._limits import (
    CUT_IN_THE_PROCESS,
    ENV_NAME,
    LIMITS,
    bounds,
    limits_from_env,
    limits_to_env,
)
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin import _notebook_runner as runner
from beanie.platform.admin import _notebooks as notebooks
from beanie.platform.admin._notebook_container import (
    ContainerNotebooks,
    NotebookGateway,
)
from beanie.platform.admin._notebooks import child_env
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY, invoke_admin, write_admin_config
from tests.support.database import init_on, server_dsn
from tests.support.notebook_runner import (
    FakeChannel,
    RecordingJournal,
    RecordingRunnerClient,
)
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

DOCS = REPOSITORY / "docs" / "batteries"
TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
GATEWAY = "g" * 32


class Pet(Document):
    name: str
    legs: int = 4


DEFAULTS = {
    "max_notebooks": 5,
    "max_cells": 60,
    "max_code": 100_000,
    "max_text": 20_000,
    "max_stream": 64_000,
    "max_stream_slack": 100,
    "max_rows": 200,
    "max_columns": 40,
    "max_notebook_title": 60,
    "max_cell_text": 80,
    "max_cell_value": 1_000,
    "max_column_name": 200,
    "max_source_name": 100,
    "max_error_name": 100,
    "max_error_message": 500,
    "max_failed_message": 1_000,
    "max_reason": 100,
    "max_upload": 64 * 1024 * 1024,
    "max_file_compressed": 8 * 1024 * 1024,
    "max_cell_output": 1_048_576,
    "max_import_title": 120,
    "notebook_import_parallel": 4,
}

UPPER = {
    "max_notebooks": 50,
    "max_cells": 500,
    "max_code": 1_000_000,
    "max_notebook_title": 200,
    "max_text": 200_000,
    "max_stream": 1_000_000,
    "max_stream_slack": 1_000,
    "max_rows": 2_000,
    "max_columns": 200,
    "max_cell_text": 500,
    "max_cell_value": 10_000,
    "max_column_name": 1_000,
    "max_source_name": 1_000,
    "max_error_name": 500,
    "max_error_message": 5_000,
    "max_failed_message": 10_000,
    "max_reason": 1_000,
    "max_upload": 256 * 1024 * 1024,
    "max_file_compressed": 64 * 1024 * 1024,
    "max_cell_output": 10_000_000,
    "max_import_title": 500,
    "notebook_import_parallel": 8,
}

HIGH = NotebookLimits(
    max_text=30_000,
    max_stream=70_000,
    max_rows=300,
    max_columns=50,
    max_cell_text=200,
    max_error_message=900,
)


def _doc_page(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


@pytest.fixture
async def panel_options(
    scratch_db: AsyncDatabase[Any],
) -> dict[str, Any]:
    await init_on(scratch_db, Pet)
    return {
        "uri": server_dsn(),
        "database_name": scratch_db.name,
        "models": [Pet],
    }


def _read_limits_toml(tmp_path: Path, text: str) -> NotebookLimits:
    path = write_admin_config(tmp_path, text)
    ctx = click.Context(click.Command("admin"))
    read_config(ctx, path, CONFIG_SPEC)
    return _notebook_limits(ctx, NotebookLimits, bounds)


async def _new_notebook(client: Any) -> str:
    response = await client.post("/notebook", headers=TOKEN)
    assert response.status_code == 303
    return response.headers["location"].rsplit("/", 1)[1]


# ----------------------------------------------------------- model & bounds


def test_the_model_has_exactly_these_fields_with_these_defaults() -> None:
    assert NotebookLimits().model_dump() == DEFAULTS
    assert NotebookLimits() == LIMITS


def test_the_model_is_frozen() -> None:
    limits: Any = LIMITS
    with pytest.raises(ValidationError):
        limits.max_cells = 1


@pytest.mark.parametrize("field", sorted(DEFAULTS))
def test_a_limit_must_be_a_whole_number_above_zero(field: str) -> None:
    with pytest.raises(ValidationError):
        NotebookLimits(**{field: 0})


def test_an_unknown_limit_is_refused() -> None:
    with pytest.raises(ValidationError):
        NotebookLimits(max_pages=3)


def test_the_table_of_bounds_covers_every_field() -> None:
    assert set(UPPER) == set(NotebookLimits.model_fields)
    assert list(LIMIT_NAMES) == list(NotebookLimits.model_fields)


@pytest.mark.parametrize("field", sorted(UPPER))
def test_a_limit_may_be_as_high_as_its_bound_and_not_higher(
    field: str,
) -> None:
    assert (
        getattr(NotebookLimits(**{field: UPPER[field]}), field)
        == (UPPER[field])
    )
    with pytest.raises(ValidationError) as caught:
        NotebookLimits(**{field: UPPER[field] + 1})
    assert field in str(caught.value)


@pytest.mark.parametrize("field", sorted(UPPER))
def test_a_limit_may_be_as_low_as_one(field: str) -> None:
    assert getattr(NotebookLimits(**{field: 1}), field) == 1


# --------------------------------------------------------- AdminConfig & TOML


def test_admin_config_holds_default_and_custom_limits() -> None:
    assert AdminConfig().notebook_limits == NotebookLimits()
    config = AdminConfig(notebook_limits=NotebookLimits(max_cells=3))
    assert config.notebook_limits.max_cells == 3
    assert config.notebook_limits.max_rows == NotebookLimits().max_rows
    bad_limits: Any = 3
    with pytest.raises(ValidationError, match="notebook_limits"):
        AdminConfig(notebook_limits=bad_limits)


def test_the_config_file_gives_the_limits_or_falls_back_to_defaults(
    tmp_path: Path,
) -> None:
    custom = _read_limits_toml(
        tmp_path, "[admin.notebook_limits]\nmax_cells = 7\nmax_rows = 50\n"
    )
    assert custom.max_cells == 7
    assert custom.max_rows == 50
    assert custom.max_columns == 40

    default = _read_limits_toml(tmp_path, "[admin]\nassistant = false\n")
    assert default == NotebookLimits()


def test_invalid_limits_in_config_file_stop_cli_start_with_reason(
    tmp_path: Path,
) -> None:
    above = write_admin_config(
        tmp_path, "[admin.notebook_limits]\nmax_cells = 501\n", "above.toml"
    )
    res_above = invoke_admin(
        "--connection-string", server_dsn(), "--config", above
    )
    assert res_above.exit_code != 0
    assert (
        "[admin.notebook_limits] max_cells must be from 1 to 500, got 501"
        in res_above.output
    )

    zero = write_admin_config(
        tmp_path, "[admin.notebook_limits]\nmax_rows = 0\n", "zero.toml"
    )
    res_zero = invoke_admin(
        "--connection-string", server_dsn(), "--config", zero
    )
    assert res_zero.exit_code != 0
    assert (
        "[admin.notebook_limits] max_rows must be from 1 to 2000, got 0"
        in res_zero.output
    )

    unknown = write_admin_config(
        tmp_path, "[admin.notebook_limits]\nmax_pages = 3\n", "unknown.toml"
    )
    res_unknown = invoke_admin(
        "--connection-string", server_dsn(), "--config", unknown
    )
    assert res_unknown.exit_code != 0
    assert "max_pages is not a setting" in res_unknown.output

    wrong_type = write_admin_config(
        tmp_path,
        '[admin.notebook_limits]\nmax_cells = "many"\n',
        "wrong_type.toml",
    )
    res_type = invoke_admin(
        "--connection-string", server_dsn(), "--config", wrong_type
    )
    assert res_type.exit_code != 0
    assert "[admin.notebook_limits] max_cells must be" in res_type.output


# --------------------------------------------------------- notebook & panel


def test_notebooks_obey_cell_code_count_title_table_and_stream_limits() -> (
    None
):
    book = notebooks.Notebooks(server_dsn(), None, []).create("me")
    for _ in range(LIMITS.max_cells - 1):
        book.add_cell()
    with pytest.raises(
        NotebookError, match=f"at most {LIMITS.max_cells} cells"
    ):
        book.add_cell()

    single = notebooks.Notebooks(server_dsn(), None, []).create("me")
    single.set_code(single.cells[0].id, "x" * LIMITS.max_code)
    with pytest.raises(NotebookError, match=f"{LIMITS.max_code} characters"):
        single.set_code(single.cells[0].id, "x" * (LIMITS.max_code + 1))

    many = notebooks.Notebooks(server_dsn(), None, [])
    for _ in range(LIMITS.max_notebooks):
        many.create("me")
    with pytest.raises(
        NotebookError, match=f"{LIMITS.max_notebooks} notebooks"
    ):
        many.create("me")

    title = "a" * (LIMITS.max_notebook_title + 7)
    named = notebooks.Notebooks(server_dsn(), None, []).create("me", title)
    assert named.title == (
        "a" * LIMITS.max_notebook_title
        + f" [cut, {LIMITS.max_notebook_title + 7} characters]"
    )

    raw_table = {
        "columns": [f"c{i}" for i in range(LIMITS.max_columns + 5)],
        "rows": [],
    }
    assert (
        len(notebooks.clean_table(raw_table, LIMITS)["columns"])
        == LIMITS.max_columns
    )

    room = LIMITS.max_stream + LIMITS.max_stream_slack
    item = {"type": "stream", "name": "stdout", "text": "s" * (room + 10)}
    text = notebooks.clean_outputs([item], LIMITS)[0]["text"]
    assert text.startswith("s" * room)
    assert text.endswith(f"(limit {room})]")


def test_the_cleaning_of_what_a_cell_showed_obeys_custom_limits() -> None:
    small = NotebookLimits(max_columns=2, max_rows=1, max_text=5)
    table = {
        "columns": ["a", "b", "c"],
        "rows": [[{"text": "1"}] * 3] * 3,
    }
    shown = notebooks.clean_table(table, small)
    assert shown["columns"] == ["a", "b"]
    assert len(shown["rows"]) == 1
    text = notebooks.clean_outputs([{"type": "text", "text": "x" * 9}], small)[
        0
    ]["text"]
    assert text.startswith("xxxxx\n[text shown 5 of 9 characters")


async def test_the_panel_obeys_the_cell_code_and_notebook_limits_of_its_config(
    make_client: Any, panel_options: dict[str, Any]
) -> None:
    opts = panel_options

    cell_cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_limits=NotebookLimits(max_cells=2),
    )
    client = await make_client(cell_cfg, **opts)
    notebook = await _new_notebook(client)
    add = f"/notebook/{notebook}/cells"
    first = await client.post(add, data={"after": "c1"}, headers=TOKEN)
    assert "flash" not in first.headers["location"]
    second = await client.post(add, data={"after": "c1"}, headers=TOKEN)
    assert "flash=cells" in second.headers["location"]
    page = await client.get(second.headers["location"])
    assert "A notebook has at most 2 cells." in page.text

    code_cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_limits=NotebookLimits(max_code=10),
    )
    code_client = await make_client(code_cfg, **opts)
    code_book = await _new_notebook(code_client)
    saved = await code_client.post(
        f"/notebook/{code_book}/cells/c1/code",
        data={"code": "x" * 11},
        headers=TOKEN,
    )
    assert saved.status_code >= 400
    assert "10 characters" in saved.text

    count_cfg = AdminConfig(
        key=KEY,
        notebook=NotebookMode.LOCAL,
        notebook_uri=server_dsn(),
        notebook_limits=NotebookLimits(max_notebooks=1),
    )
    count_client = await make_client(count_cfg, **opts)
    await _new_notebook(count_client)
    again = await count_client.post("/notebook", headers=TOKEN)
    assert "flash=notebooks" in again.headers["location"]
    shown = await count_client.get(again.headers["location"])
    assert "You can have 1 notebooks" in shown.text


# ---------------------------------------------- limits reach processes


@pytest.mark.parametrize("field", CUT_IN_THE_PROCESS)
def test_the_raised_object_and_env_carry_every_process_limit(
    field: str,
) -> None:
    assert getattr(HIGH, field) != getattr(LIMITS, field)
    assert AdminConfig(notebook_limits=HIGH).notebook_limits == HIGH
    env = child_env(server_dsn(), "db", [], limits=HIGH)
    assert json.loads(env[ENV_NAME])[field] == getattr(HIGH, field)

    default = getattr(NotebookLimits(), field)
    assert (
        getattr(
            AdminConfig(
                notebook_limits=NotebookLimits(**{field: default + 1})
            ).notebook_limits,
            field,
        )
        == default + 1
    )
    assert (
        getattr(
            AdminConfig(
                notebook_limits=NotebookLimits(**{field: default})
            ).notebook_limits,
            field,
        )
        == default
    )
    assert (
        getattr(
            AdminConfig(
                notebook_limits=NotebookLimits(**{field: 1})
            ).notebook_limits,
            field,
        )
        == 1
    )


def test_the_environment_text_round_trips_and_defaults_are_the_fallback() -> (
    None
):
    assert limits_from_env(limits_to_env(HIGH)) == NotebookLimits(
        **{k: getattr(HIGH, k) for k in CUT_IN_THE_PROCESS}
    )
    assert limits_from_env("") == LIMITS
    assert limits_from_env("not json") == LIMITS
    assert limits_from_env('{"max_text": 0}') == LIMITS


def test_outputs_tables_cells_and_charts_obey_given_limits() -> None:
    text = "x" * 25_000
    assert "limit 20000" in values.outputs_for(text)[0]["text"]
    assert "limit" not in values.outputs_for(text, HIGH)[0]["text"]

    rows = [{f"c{j}": j for j in range(60)} for _ in range(400)]
    default_table = values.table_for(rows)
    assert len(default_table["rows"]) == LIMITS.max_rows
    assert len(default_table["columns"]) == LIMITS.max_columns
    raised_table = values.table_for(rows, limits=HIGH)
    assert len(raised_table["rows"]) == 300
    assert len(raised_table["columns"]) == 50
    assert raised_table["truncated"] is True

    assert describe("y" * 150, table=True).text.endswith("\u2026")
    assert not describe("y" * 150, table=True, short=200).text.endswith(
        "\u2026"
    )


async def test_a_stream_is_cut_at_the_number_it_is_given() -> None:
    code = "print('z' * 66000)"
    low: list[dict[str, Any]] = []
    await runner.run_cell(code, {}, low, NotebookLimits(), values.outputs_for)
    assert "limit 64000" in low[0]["text"]
    high: list[dict[str, Any]] = []
    await runner.run_cell(code, {}, high, HIGH, values.outputs_for)
    assert "limit" not in high[0]["text"]


async def test_the_process_reads_its_numbers_from_the_environment(
    monkeypatch: Any, scratch_db: AsyncDatabase[Any]
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", "")
    monkeypatch.setenv(ENV_NAME, limits_to_env(HIGH))
    channel = FakeChannel()
    task = asyncio.create_task(runner.serve(channel))
    channel.feed({"op": "run", "id": "c1", "code": "print('z' * 66000)"})
    for _ in range(600):
        if len(channel.sent) >= 2:
            break
        await asyncio.sleep(0.05)
    channel.feed({"op": "exit"})
    await asyncio.wait_for(task, 60)
    text = channel.sent[1]["outputs"][0]["text"]
    assert "limit" not in text
    assert len(text) == 66_001
    assert ENV_NAME not in os.environ


async def test_container_start_carries_custom_limits_and_omits_defaults() -> (
    None
):
    custom_client = RecordingRunnerClient()
    gateway = NotebookGateway(
        SimpleNamespace(journal=RecordingJournal()), GATEWAY
    )
    books = ContainerNotebooks(custom_client, gateway, limits=HIGH)
    await books.create("ana").process.start()
    assert custom_client.started[0]["notebook_limits"] == json.loads(
        limits_to_env(HIGH)
    )

    default_client = RecordingRunnerClient()
    default_books = ContainerNotebooks(default_client, gateway)
    await default_books.create("ana").process.start()
    assert default_client.started[0]["notebook_limits"] is None


# ----------------------------------------------------------- docs alignment


def test_notebook_and_server_docs_match_limits_model() -> None:
    notebook_text = " ".join(_doc_page("admin-notebook.md").split())
    assert (
        f"{LIMITS.max_notebooks} notebooks per person, "
        f"{LIMITS.max_cells} cells per notebook, "
        f"{LIMITS.max_code:,} characters per cell"
    ) in notebook_text
    assert "above its default is refused" not in notebook_text
    assert "reach the process that runs a cell" in notebook_text

    rows: dict[str, tuple[int, int]] = {}
    for line in _doc_page("admin-notebook.md").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 4 and re.fullmatch(r"`[a-z_]+`", cells[0]):
            rows[cells[0].strip("`")] = (int(cells[1]), int(cells[2]))
    expected = {
        name: (getattr(LIMITS, name), bounds(name)[1])
        for name in NotebookLimits.model_fields
    }
    assert rows == expected

    server_text = " ".join(_doc_page("admin-config.md").split())
    assert "[admin.notebook_limits]" in server_text
    assert "AdminConfig.notebook_limits" in server_text
    assert "max_cells" in server_text
    low, high = bounds("max_cells")
    assert "`max_cells = 100`" in server_text
    assert low <= 100 <= high
    assert f"at most {high}" in server_text
