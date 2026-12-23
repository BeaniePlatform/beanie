"""Scenario tests for standalone `beanie.notebook.setup()` outside the Admin panel."""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import NotebookError
from beanie.notebook import NotebookSession, setup
from beanie.notebook import _session as session_module
from tests.support.database import dsn_with_database, scratch_database
from tests.support.notebook_runner import (
    remove_sys_path,
    with_sys_path,
    write_importable_module,
)

pytestmark = pytest.mark.scenario

CATALOG_MODULE_SOURCE = (
    "from beanie import Document\n"
    "from pymongo import ASCENDING, IndexModel\n"
    "\n"
    "class CatalogEntry(Document):\n"
    "    title: str\n"
    "    price: int = 10\n"
    "\n"
    "    class Settings:\n"
    '        name = "catalog_entries"\n'
    '        indexes = [IndexModel([("title", ASCENDING)], name="idx_catalog_title")]\n'
)


@pytest.fixture(autouse=True)
def _reset_session() -> Iterator[None]:
    session_module.forget()
    yield
    session_module.forget()


@pytest.fixture
def catalog_module(tmp_path: Path) -> Iterator[str]:
    module_name = "nb_scenario_standalone_catalog"
    write_importable_module(tmp_path, module_name, CATALOG_MODULE_SOURCE)
    added = with_sys_path(tmp_path)
    try:
        yield module_name
    finally:
        remove_sys_path(added, [module_name])


@pytest.fixture
async def notebook_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("nb_scenario_standalone_setup") as db:
        yield db


async def test_standalone_setup_idempotent_concurrent_skips_indexes_and_guards_outside_chart(
    notebook_db: AsyncDatabase[Any],
    catalog_module: str,
    monkeypatch: Any,
) -> None:
    """NB-06: Standalone setup() initializes with skip_indexes=True, is idempotent across threads,
    refuses setup(uri=...) after init, and outside chart.bar raises NotebookError(code='chart')."""
    uri = dsn_with_database(notebook_db.name)
    monkeypatch.setenv("BEANIE_NOTEBOOK_URI", uri)
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", catalog_module)

    first = await setup()
    try:
        assert isinstance(first, NotebookSession)
        assert len(first.models) == 1
        entry_cls = first.models[0]
        assert entry_cls.__name__ == "CatalogEntry"

        # skip_indexes=True: fresh database still has no collections or indexes created
        assert await notebook_db.list_collection_names() == []

        # Query works against real MongoDB
        assert await entry_cls.find().to_list() == []
        await entry_cls(title="Lamp", price=25).insert()
        found = await entry_cls.find().to_list()
        assert len(found) == 1
        assert found[0].title == "Lamp"

        # Subsequent call returns the exact same session
        second = await setup()
        assert second is first

        # Concurrent call from another thread / event loop returns the exact same session
        def _call_in_thread() -> NotebookSession:
            return asyncio.run(setup())

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_call_in_thread)
            f2 = pool.submit(_call_in_thread)
            assert f1.result(timeout=10) is first
            assert f2.result(timeout=10) is first

        # Calling setup(uri=...) after init raises NotebookError(code="setup") with hint
        other_uri = dsn_with_database(f"{notebook_db.name}_other")
        with pytest.raises(NotebookError) as setup_err:
            await setup(uri=other_uri)
        assert setup_err.value.beanie_code == "setup"
        assert setup_err.value.beanie_hint

        # Calling chart.bar(...) outside the panel raises NotebookError(code="chart") with hint
        with pytest.raises(NotebookError) as chart_err:
            first.chart.bar({"a": 1})
        assert chart_err.value.beanie_code == "chart"
        assert chart_err.value.beanie_hint
    finally:
        await first.client.close()
