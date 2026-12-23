"""Feature tests for `run_migrate`: text directions, upfront settings validation,
and closing MongoDB client connections on both success and failure."""

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from beanie.exceptions import MigrationError, MigrationSettingsError
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import RunningDirections
from tests.support.database import (
    dsn_with_database,
    scratch_database,
    server_dsn,
    unique_database_name,
    wait_for_no_connections,
)
from tests.support.servers import closed_dsn

pytestmark = pytest.mark.feature

WORK_COLLECTION = "run_migrate_work"


def _migration_text(
    db_name: str, tag: str, *, fail_forward: bool = False
) -> str:
    raising = (
        "        raise RuntimeError('forward failed')\n"
        if fail_forward
        else ""
    )
    return (
        "from beanie import Document\n"
        "from beanie.migrations import free_fall_migration\n"
        "\n\n"
        "class WorkItem(Document):\n"
        "    tag: str\n"
        "    way: str\n"
        "\n"
        "    class Settings:\n"
        f"        name = {WORK_COLLECTION!r}\n"
        "\n\n"
        "class Forward:\n"
        "    @free_fall_migration(document_models=[WorkItem])\n"
        "    async def go(self, session):\n"
        f"        await session.client[{db_name!r}][{WORK_COLLECTION!r}].insert_one(\n"
        f"            {{'tag': {tag!r}, 'way': 'f'}}, session=session\n"
        "        )\n"
        f"{raising}\n\n"
        "class Backward:\n"
        "    @free_fall_migration(document_models=[WorkItem])\n"
        "    async def undo(self, session):\n"
        f"        await session.client[{db_name!r}][{WORK_COLLECTION!r}].insert_one(\n"
        f"            {{'tag': {tag!r}, 'way': 'b'}}, session=session\n"
        "        )\n"
    )


def _make_folder(
    root: Path, db_name: str, tags: list[str], failing: tuple[str, ...] = ()
) -> Path:
    folder = root / "migrations"
    folder.mkdir()
    for index, tag in enumerate(tags, start=1):
        text = _migration_text(db_name, tag, fail_forward=tag in failing)
        (folder / f"{index:03d}_{tag}.py").write_text(text, encoding="utf-8")
    return folder


def _settings_for(
    folder: Path, db_name: str, uri: str | None = None, **changes: Any
) -> MigrationSettings:
    values: dict[str, Any] = {
        "connection_string": uri or server_dsn(),
        "database": db_name,
        "out": folder,
        "direction": RunningDirections.FORWARD,
        "distance": 0,
        "allow_index_dropping": False,
        "use_transaction": False,
    }
    values.update(changes)
    return MigrationSettings(**values)


@pytest.mark.parametrize("direction", ["FORWARD", "BACKWARD"])
async def test_direction_may_be_given_as_text(
    tmp_path: Path, direction: str
) -> None:
    async with scratch_database("run_mig") as db:
        folder = _make_folder(tmp_path, db.name, ["a"])
        if direction == "BACKWARD":
            await run_migrate(_settings_for(folder, db.name))
            await db[WORK_COLLECTION].delete_many({})
        await run_migrate(_settings_for(folder, db.name, direction=direction))
        rows = [
            (row["tag"], row["way"])
            async for row in db[WORK_COLLECTION].find({}).sort("_id")
        ]
        expected = [("a", "b")] if direction == "BACKWARD" else [("a", "f")]
        assert rows == expected


@pytest.mark.parametrize("direction", ["SIDEWAYS", "", None, 5])
async def test_wrong_direction_is_refused_before_connecting(
    tmp_path: Path, direction: Any
) -> None:
    db_name = unique_database_name("bad_dir")
    settings = _settings_for(
        tmp_path, db_name, uri=closed_dsn(db_name, timeout_ms=5000)
    )
    settings.direction = direction
    with pytest.raises(MigrationSettingsError) as caught:
        await run_migrate(settings)
    assert "FORWARD" in str(caught.value)
    assert "BACKWARD" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "--forward" in caught.value.beanie_hint
    assert "--backward" in caught.value.beanie_hint


@pytest.mark.parametrize("distance", [-1, -50, "3", 1.5, None, True])
async def test_wrong_distance_is_refused_before_connecting(
    tmp_path: Path, distance: Any
) -> None:
    db_name = unique_database_name("bad_dist")
    settings = _settings_for(
        tmp_path, db_name, uri=closed_dsn(db_name, timeout_ms=5000)
    )
    settings.distance = distance
    with pytest.raises(MigrationSettingsError) as caught:
        await run_migrate(settings)
    if isinstance(distance, int) and not isinstance(distance, bool):
        assert "0" in str(caught.value)
        assert "positive" in str(caught.value)
    else:
        assert "whole number" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "--distance 1" in caught.value.beanie_hint


async def test_negative_distance_text_asks_for_zero_or_positive(
    tmp_path: Path,
) -> None:
    db_name = unique_database_name("neg_dist")
    settings = _settings_for(
        tmp_path, db_name, uri=closed_dsn(db_name, timeout_ms=5000)
    )
    settings.distance = -2
    with pytest.raises(MigrationSettingsError) as caught:
        await run_migrate(settings)
    assert "0" in str(caught.value)
    assert "positive" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "--distance 1" in caught.value.beanie_hint


def test_settings_error_is_also_a_value_error() -> None:
    assert issubclass(MigrationSettingsError, ValueError)


async def test_connection_is_closed_after_a_normal_run(tmp_path: Path) -> None:
    app_name = f"run_mig_ok_{uuid4().hex[:10]}"
    async with scratch_database("run_mig_close") as db:
        folder = _make_folder(tmp_path, db.name, ["a"])
        uri = dsn_with_database(db.name, appName=app_name)
        await run_migrate(_settings_for(folder, db.name, uri=uri))
        await wait_for_no_connections(db.client, app_name)


async def test_connection_is_closed_after_a_failed_migration(
    tmp_path: Path,
) -> None:
    app_name = f"run_mig_fail_{uuid4().hex[:10]}"
    async with scratch_database("run_mig_fail") as db:
        folder = _make_folder(tmp_path, db.name, ["a"], failing=("a",))
        uri = dsn_with_database(db.name, appName=app_name)
        with pytest.raises(RuntimeError, match="forward failed"):
            await run_migrate(_settings_for(folder, db.name, uri=uri))
        await wait_for_no_connections(db.client, app_name)


async def test_connection_is_closed_after_a_failure_building_the_list(
    tmp_path: Path,
) -> None:
    app_name = f"run_mig_build_{uuid4().hex[:10]}"
    async with scratch_database("run_mig_build") as db:
        folder = _make_folder(tmp_path, db.name, ["a"])
        (folder / "002_broken.py").write_text(
            "raise ImportError('bad')\n", encoding="utf-8"
        )
        uri = dsn_with_database(db.name, appName=app_name)
        with pytest.raises(MigrationError):
            await run_migrate(_settings_for(folder, db.name, uri=uri))
        await wait_for_no_connections(db.client, app_name)
