"""Feature tests for `beanie.notebook.setup()` inside and outside the admin panel."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import IntrospectionError, NotebookError
from beanie.notebook import NotebookSession, setup
from beanie.notebook import _session as session_module
from beanie.notebook._kernel.chart import Chart
from beanie.platform.admin import _notebook_runner as runner
from beanie.platform.admin._notebooks import Notebooks, to_ipynb
from tests.support.database import dsn_with_database, server_dsn
from tests.support.notebook_runner import (
    FakeChannel,
    is_client_closed,
    open_mongo_clients,
    remove_sys_path,
    with_sys_path,
    write_importable_module,
)
from tests.support.process import REPOSITORY as ROOT

pytestmark = pytest.mark.feature

PACKAGE = ROOT / "beanie" / "notebook"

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


@pytest.fixture(autouse=True)
def _nothing_set_up() -> Iterator[None]:
    session_module.forget()
    yield
    session_module.forget()


@pytest.fixture
def pet_module(tmp_path: Path) -> Iterator[str]:
    name = "nb_setup_pets"
    write_importable_module(tmp_path, name, PET_MODULE_SOURCE)
    added = with_sys_path(tmp_path)
    try:
        yield name
    finally:
        remove_sys_path(added, [name])


@pytest.fixture
def outside_uri(scratch_db: AsyncDatabase[Any]) -> str:
    return dsn_with_database(scratch_db.name)


@pytest.fixture
def outside(
    monkeypatch: Any,
    scratch_db: AsyncDatabase[Any],
    outside_uri: str,
) -> AsyncDatabase[Any]:
    monkeypatch.setenv("BEANIE_NOTEBOOK_URI", outside_uri)
    monkeypatch.delenv("BEANIE_NOTEBOOK_MODELS", raising=False)
    return scratch_db


async def test_outside_the_panel_the_address_comes_from_the_environment(
    outside: AsyncDatabase[Any],
) -> None:
    nb = await setup()
    try:
        assert isinstance(nb, NotebookSession)
        assert (await nb.db.command("ping"))["ok"] == pytest.approx(1.0)
        assert nb.models == ()
    finally:
        await nb.client.close()


async def test_the_models_named_in_the_environment_are_ready_to_use(
    outside: AsyncDatabase[Any],
    monkeypatch: Any,
    pet_module: str,
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", pet_module)
    nb = await setup()
    try:
        [pet_cls] = nb.models
        assert pet_cls.__name__ == "Pet"
        await pet_cls(name="rex").insert()
        assert (await pet_cls.find_one(pet_cls.name == "rex")) is not None
    finally:
        await nb.client.close()


async def test_a_second_call_gives_the_same_answer(
    outside: AsyncDatabase[Any], monkeypatch: Any
) -> None:
    first = await setup()
    try:
        monkeypatch.setenv(
            "BEANIE_NOTEBOOK_URI", dsn_with_database("other_unused_db")
        )
        assert await setup() is first
    finally:
        await first.client.close()


async def test_without_an_address_the_error_says_what_to_set(
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv("BEANIE_NOTEBOOK_URI", raising=False)
    with pytest.raises(NotebookError) as caught:
        await setup()
    assert caught.value.beanie_code == "setup"
    assert "BEANIE_NOTEBOOK_URI" in str(caught.value)
    assert caught.value.beanie_hint


async def test_outside_the_panel_an_address_may_be_given_on_the_first_call(
    monkeypatch: Any, outside_uri: str
) -> None:
    monkeypatch.delenv("BEANIE_NOTEBOOK_URI", raising=False)
    nb = await setup(uri=outside_uri)
    try:
        assert (await nb.db.command("ping"))["ok"] == pytest.approx(1.0)
    finally:
        await nb.client.close()


async def test_a_new_address_after_the_first_call_is_refused(
    outside: AsyncDatabase[Any], outside_uri: str
) -> None:
    nb = await setup()
    try:
        with pytest.raises(NotebookError) as caught:
            await setup(uri=outside_uri)
        assert caught.value.beanie_code == "setup"
        assert "already set" in str(caught.value)
        assert caught.value.beanie_hint
    finally:
        await nb.client.close()


@pytest.mark.parametrize("kind", ["bar", "line", "hist"])
async def test_outside_the_panel_the_chart_says_where_it_draws(
    outside: AsyncDatabase[Any], kind: str
) -> None:
    nb = await setup()
    try:
        with pytest.raises(NotebookError) as caught:
            getattr(nb.chart, kind)({"a": 1})
        assert caught.value.beanie_code == "chart"
        assert "draws in the Beanie admin notebook" in str(caught.value)
        assert caught.value.beanie_hint
    finally:
        await nb.client.close()


async def test_inside_the_panel_setup_gives_what_the_process_made(
    monkeypatch: Any,
    scratch_db: AsyncDatabase[Any],
    pet_module: str,
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", pet_module)
    namespace, names, client = await runner.prepare(Chart())
    try:
        nb = await setup()
        assert "db" not in namespace
        assert isinstance(nb.db, AsyncDatabase)
        assert nb.db.name == scratch_db.name
        assert nb.chart is namespace["chart"]
        assert nb.client is client
        assert [m.__name__ for m in nb.models] == names == ["Pet"]
    finally:
        await client.close()


async def test_inside_the_panel_a_change_of_the_connection_is_refused(
    monkeypatch: Any, scratch_db: AsyncDatabase[Any]
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", "")
    _, _, client = await runner.prepare(Chart())
    try:
        with pytest.raises(NotebookError) as caught:
            await setup(uri=dsn_with_database("elsewhere_unused"))
        assert caught.value.beanie_code == "setup"
        assert "already set" in str(caught.value)
        assert "by the panel" in str(caught.value)
        assert caught.value.beanie_hint
    finally:
        await client.close()


async def test_when_the_process_ends_the_panel_connection_is_forgotten(
    monkeypatch: Any, scratch_db: AsyncDatabase[Any]
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", "")
    monkeypatch.delenv("BEANIE_NOTEBOOK_URI", raising=False)
    _, _, client = await runner.prepare(Chart())
    await client.close()
    session_module.forget()
    with pytest.raises(NotebookError, match="BEANIE_NOTEBOOK_URI") as caught:
        await setup()
    assert caught.value.beanie_code == "setup"
    assert caught.value.beanie_hint


def test_the_package_imports_without_the_panel_and_the_kernel_package(
    tmp_path: Path,
) -> None:
    hidden = tmp_path / "beanie_notebook"
    hidden.mkdir()
    (hidden / "__init__.py").write_text(
        "raise ImportError('hidden by the test')\n", encoding="utf-8"
    )
    code = (
        "import json, sys\n"
        "import beanie.notebook\n"
        "print(json.dumps({'admin': 'beanie.platform.admin' in sys.modules}))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(tmp_path), env.get("PYTHONPATH", "")]
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == {"admin": False}


RUN_CELLS = (
    "import ast, asyncio, json, sys\n"
    "data = json.load(open(sys.argv[1]))\n"
    "async def main():\n"
    "    names = {}\n"
    "    for cell in data['cells']:\n"
    "        if cell['cell_type'] != 'code':\n"
    "            continue\n"
    "        flags = ast.PyCF_ALLOW_TOP_LEVEL_AWAIT\n"
    "        code = compile(''.join(cell['source']), '<cell>', 'exec', flags=flags)\n"
    "        result = eval(code, names)\n"
    "        if asyncio.iscoroutine(result):\n"
    "            await result\n"
    "asyncio.run(main())\n"
)


def test_a_file_exported_from_the_panel_runs_in_a_clean_environment(
    tmp_path: Path, scratch_db: AsyncDatabase[Any], outside_uri: str
) -> None:
    book = Notebooks(server_dsn(), None, []).create("me", "Sales")
    book.cells[0].code = "print('db:', db.name)"
    exported = tmp_path / "book.ipynb"
    exported.write_text(json.dumps(to_ipynb(book)), encoding="utf-8")
    clean = {
        key: value
        for key, value in os.environ.items()
        if key in ("PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP")
    }
    clean["BEANIE_NOTEBOOK_URI"] = outside_uri
    done = subprocess.run(
        [sys.executable, "-c", RUN_CELLS, str(exported)],
        cwd=ROOT,
        env=clean,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert f"db: {scratch_db.name}" in done.stdout


async def test_when_the_notebook_process_ends_setup_has_nothing_left(
    monkeypatch: Any, scratch_db: AsyncDatabase[Any]
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_DSN", server_dsn())
    monkeypatch.setenv("BEANIE_NOTEBOOK_DATABASE", scratch_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", "")
    monkeypatch.delenv("BEANIE_NOTEBOOK_URI", raising=False)
    channel = FakeChannel()
    channel.close()
    await runner.serve(channel)
    with pytest.raises(NotebookError, match="BEANIE_NOTEBOOK_URI") as caught:
        await setup()
    assert caught.value.beanie_code == "setup"
    assert caught.value.beanie_hint


async def test_two_first_calls_at_once_make_one_session_and_one_client(
    outside: AsyncDatabase[Any],
    monkeypatch: Any,
    pet_module: str,
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", pet_module)
    before = open_mongo_clients()
    first, second = await asyncio.gather(setup(), setup())
    try:
        assert first is second
        made = [
            c for key, c in open_mongo_clients().items() if key not in before
        ]
        assert len(made) == 1
    finally:
        await first.client.close()


async def test_a_setup_that_cannot_reach_the_database_closes_its_client(
    monkeypatch: Any,
    outside_uri: str,
    pet_module: str,
) -> None:
    monkeypatch.delenv("BEANIE_NOTEBOOK_URI", raising=False)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", pet_module)
    wrong = outside_uri.replace("://", "://nobody:wrong@", 1)
    before = open_mongo_clients()
    with pytest.raises(NotebookError) as caught:
        await setup(uri=wrong)
    assert caught.value.beanie_code == "setup"
    assert "could not use the database" in str(caught.value)
    assert caught.value.beanie_hint
    made = [c for key, c in open_mongo_clients().items() if key not in before]
    assert len(made) == 1
    assert await is_client_closed(made[0])


async def test_after_a_failed_setup_the_next_call_may_try_again(
    monkeypatch: Any,
    outside_uri: str,
    pet_module: str,
) -> None:
    monkeypatch.delenv("BEANIE_NOTEBOOK_URI", raising=False)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", pet_module)
    wrong = outside_uri.replace("://", "://nobody:wrong@", 1)
    with pytest.raises(NotebookError) as caught:
        await setup(uri=wrong)
    assert caught.value.beanie_code == "setup"
    assert "could not use the database" in str(caught.value)
    assert caught.value.beanie_hint
    nb = await setup(uri=outside_uri)
    try:
        assert [m.__name__ for m in nb.models] == ["Pet"]
    finally:
        await nb.client.close()


async def test_a_setup_that_cannot_load_the_models_says_so_and_is_not_kept(
    outside: AsyncDatabase[Any], monkeypatch: Any
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", "tests.admin.no_such_models")
    with pytest.raises(IntrospectionError) as caught:
        await setup()
    assert "tests.admin.no_such_models" in str(caught.value)
    assert caught.value.beanie_hint
    monkeypatch.delenv("BEANIE_NOTEBOOK_MODELS")
    nb = await setup()
    try:
        assert nb.models == ()
    finally:
        await nb.client.close()


def test_two_event_loops_one_after_the_other_both_make_one_session(
    monkeypatch: Any,
    outside_uri: str,
    pet_module: str,
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_URI", outside_uri)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", pet_module)

    async def two_first_calls() -> bool:
        first, second = await asyncio.gather(setup(), setup())
        await first.client.close()
        return first is second

    assert asyncio.run(two_first_calls())
    session_module.forget()
    assert asyncio.run(two_first_calls())


def test_first_calls_from_several_threads_make_one_session_and_one_client(
    monkeypatch: Any,
    outside_uri: str,
    pet_module: str,
) -> None:
    monkeypatch.setenv("BEANIE_NOTEBOOK_URI", outside_uri)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", pet_module)
    before = open_mongo_clients()
    count = 6
    barrier = threading.Barrier(count)
    finished = threading.Barrier(count + 1)
    sessions: list[NotebookSession] = []

    def one_thread() -> None:
        async def first_call() -> None:
            barrier.wait()
            session = await setup()
            sessions.append(session)
            finished.wait(60)
            try:
                await session.client.admin.command("ping")
            except RuntimeError:
                return
            await session.client.close()

        asyncio.run(first_call())

    threads = [threading.Thread(target=one_thread) for _ in range(count)]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 60
    while len(sessions) < count and time.monotonic() < deadline:
        time.sleep(0.05)
    try:
        assert len(sessions) == count
        assert all(s is sessions[0] for s in sessions)
        open_clients = [
            c
            for key, c in open_mongo_clients().items()
            if key not in before and not c._closed
        ]
        assert len(open_clients) == 1
    finally:
        finished.wait(60)
        for thread in threads:
            thread.join(60)


def _is_constant(name: str, value: ast.expr | None) -> bool:
    if not name.lstrip("_").isupper() or value is None:
        return False
    if (
        isinstance(value, ast.Attribute)
        and isinstance(value.value, ast.Name)
        and value.value.id[:1].isupper()
        and value.attr.isupper()
    ):
        return True
    try:
        ast.literal_eval(value)
    except ValueError:
        return False
    return True


def _module_state(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            if (
                isinstance(target, ast.Name)
                and not target.id.startswith("__")
                and not _is_constant(target.id, node.value)
            ):
                names.add(target.id)
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            names.update(node.names)
    return names


def test_the_package_keeps_its_state_in_one_name() -> None:
    state = {path.name: _module_state(path) for path in PACKAGE.glob("*.py")}
    # `LIMITS` in `_limits.py` is a frozen Pydantic default instance, not state.
    found = {name for names in state.values() for name in names} - {"LIMITS"}
    assert len(found) == 1, state


def test_the_guard_of_the_state_finds_a_variable_and_a_global(
    tmp_path: Path,
) -> None:
    path = tmp_path / "m.py"
    path.write_text(
        "_a = 1\nB: int = 2\nLIMIT = 3\nURI_ENV = EnvName.NOTEBOOK_URI\n"
        "_STATE = Box()\n__all__ = []\n\n\ndef f():\n    global _c\n    _c = 1\n",
        encoding="utf-8",
    )
    assert _module_state(path) == {"_a", "_STATE", "_c"}


def _setup_section() -> str:
    text = (ROOT / "docs" / "batteries" / "admin-notebook.md").read_text(
        encoding="utf-8"
    )
    start = text.index("## `setup()`")
    rest = text[start + 5 :]
    end = rest.find("\n## ")
    return text[start : start + 5 + (end if end != -1 else len(rest))]


def test_the_page_names_what_setup_needs_and_gives() -> None:
    section = " ".join(_setup_section().split())
    for word in (
        "from beanie.notebook import setup",
        "BEANIE_NOTEBOOK_URI",
        "BEANIE_NOTEBOOK_MODELS",
        "NotebookSession",
        "`client`, `db`, `chart` and `models`",
        "the same session",
        "chart",
    ):
        assert word in section, word


async def test_the_example_of_the_page_runs(
    outside: AsyncDatabase[Any],
    monkeypatch: Any,
    pet_module: str,
) -> None:
    blocks = re.findall(r"```python\n(.*?)```", _setup_section(), re.S)
    assert blocks
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", pet_module)
    code = compile(
        blocks[0], "<page>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
    )
    namespace: dict[str, Any] = {}
    result = eval(code, namespace)
    if result is not None:
        await result
    try:
        assert namespace["session"] is await setup()
        assert namespace["db"] is namespace["session"].db
    finally:
        await namespace["session"].client.close()
