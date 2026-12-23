"""Missing current migration log entry stops `run_migrate` before anything runs."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from beanie.exceptions import MigrationError
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations._database import MigrationContext
from beanie.migrations._models import RunningDirections
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature

FIRST = "20240101000000_a.py"
SECOND = "20240101000001_b.py"
THIRD = "20240101000002_c.py"


@pytest.fixture
async def context() -> AsyncIterator[MigrationContext]:
    db_name = unique_database_name("missing_current")
    ctx = MigrationContext.open(server_dsn(), db_name)
    await ctx.client.admin.command("ping")
    try:
        yield ctx
    finally:
        await ctx.client.drop_database(db_name)
        await ctx.close()


def _marker_migration(marker: Path, label: str) -> str:
    return (
        "from pathlib import Path\n"
        "from beanie.migrations import free_fall_migration\n\n\n"
        "class Forward:\n"
        "    @free_fall_migration(document_models=[])\n"
        "    async def apply(self, session):\n"
        f"        Path({str(marker)!r}).write_text({label!r}, encoding='utf-8')\n"
    )


async def _log(context: MigrationContext, name: str) -> None:
    await context.database["migrations_log"].insert_one(
        {
            "is_current": True,
            "name": name,
            "ts": datetime.now(tz=UTC),
        }
    )


async def test_the_error_comes_before_anything_runs_or_is_logged(
    tmp_path: Path, context: MigrationContext
) -> None:
    marker = tmp_path / "ran.marker"
    (tmp_path / FIRST).write_text(
        _marker_migration(marker, FIRST), encoding="utf-8"
    )
    (tmp_path / THIRD).write_text(
        _marker_migration(marker, THIRD), encoding="utf-8"
    )
    await _log(context, SECOND)
    migration_settings = MigrationSettings(
        connection_string=server_dsn(),
        database=context.database.name,
        out=str(tmp_path),
        use_transaction=False,
    )
    with pytest.raises(MigrationError) as error:
        await run_migrate(migration_settings)
    assert SECOND in str(error.value)
    assert str(tmp_path) in str(error.value)
    assert error.value.beanie_hint == (
        "Put the file back under that name, or fix the migration log."
    )
    assert not marker.exists()
    logged = [
        doc
        async for doc in context.database["migrations_log"]
        .find({})
        .sort("_id")
    ]
    assert [(doc["name"], doc["is_current"]) for doc in logged] == [
        (SECOND, True)
    ]


@pytest.mark.parametrize(
    "direction", [RunningDirections.FORWARD, RunningDirections.BACKWARD]
)
async def test_both_directions_stop(
    tmp_path: Path,
    context: MigrationContext,
    direction: RunningDirections,
) -> None:
    (tmp_path / FIRST).write_text(
        "class Forward:\n    pass\n", encoding="utf-8"
    )
    await _log(context, SECOND)
    migration_settings = MigrationSettings(
        connection_string=server_dsn(),
        database=context.database.name,
        out=str(tmp_path),
        direction=direction,
        use_transaction=False,
    )
    with pytest.raises(MigrationError, match=SECOND) as error:
        await run_migrate(migration_settings)
    assert str(tmp_path) in str(error.value)
    assert error.value.beanie_hint == (
        "Put the file back under that name, or fix the migration log."
    )
