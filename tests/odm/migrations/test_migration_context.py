"""Feature tests for `MigrationContext` database isolation and concurrency."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pymongo.errors import InvalidOperation

from beanie import Document
from beanie._odm.database_context import bound_database
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import free_fall_migration
from beanie.migrations._database import MigrationContext
from beanie.migrations._models import (
    MigrationLog,
    RunningDirections,
    RunningMode,
)
from beanie.migrations._runner import MigrationNode
from tests.support.database import init_on, server_dsn, unique_database_name

pytestmark = pytest.mark.feature

EMPTY_FORWARD = "class Forward: ...\n"
LOG_COLLECTION = "migrations_log"
SHARED_COLLECTION = "context_shared_notes"


class SharedNote(Document):
    rank: int = 0

    class Settings:
        name = SHARED_COLLECTION


def _forward(distance: int = 0) -> RunningMode:
    return RunningMode(direction=RunningDirections.FORWARD, distance=distance)


async def _run(node: MigrationNode, mode: RunningMode) -> None:
    await node.run(mode, allow_index_dropping=False, use_transaction=False)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    for name in ("001_a.py", "002_b.py", "003_c.py"):
        (tmp_path / name).write_text(EMPTY_FORWARD, encoding="utf-8")
    return tmp_path


@pytest.fixture
async def contexts() -> AsyncIterator[
    tuple[MigrationContext, MigrationContext]
]:
    one = MigrationContext.open(server_dsn(), unique_database_name("ctx_one"))
    two = MigrationContext.open(server_dsn(), unique_database_name("ctx_two"))
    try:
        yield one, two
    finally:
        for context in (one, two):
            await context.client.drop_database(context.database.name)
            await context.close()


async def _current_names(context: MigrationContext) -> list[str]:
    rows = context.database[LOG_COLLECTION].find({"is_current": True})
    return [row["name"] async for row in rows]


async def _all_names(context: MigrationContext) -> list[str]:
    rows = context.database[LOG_COLLECTION].find({}).sort("_id")
    return [row["name"] async for row in rows]


async def test_two_nodes_on_two_databases_keep_their_own_log(
    folder: Path, contexts: tuple[MigrationContext, MigrationContext]
) -> None:
    one, two = contexts
    node_one = await MigrationNode.build(folder, one)
    node_two = await MigrationNode.build(folder, two)

    await _run(node_one, _forward(distance=1))
    await _run(node_two, _forward())
    node_one = await MigrationNode.build(folder, one)
    await _run(node_one, _forward())

    assert await _current_names(one) == ["003_c.py"]
    assert await _current_names(two) == ["003_c.py"]
    assert await _all_names(one) == ["001_a.py", "002_b.py", "003_c.py"]
    assert await _all_names(two) == ["001_a.py", "002_b.py", "003_c.py"]


async def test_a_run_on_one_database_does_not_write_into_the_other(
    folder: Path, contexts: tuple[MigrationContext, MigrationContext]
) -> None:
    one, two = contexts
    node_one = await MigrationNode.build(folder, one)
    await MigrationNode.build(folder, two)

    await _run(node_one, _forward())

    assert await _all_names(two) == []


async def test_a_context_is_closed_by_close() -> None:
    context = MigrationContext.open(
        server_dsn(), unique_database_name("ctx_close")
    )
    await context.client.admin.command("ping")
    await context.close()
    with pytest.raises(InvalidOperation, match="after close"):
        await context.client.admin.command("ping")


async def test_run_migrate_twice_on_two_databases_gives_two_logs(
    folder: Path,
) -> None:
    db_names = (
        unique_database_name("ctx_cli_one"),
        unique_database_name("ctx_cli_two"),
    )
    opened: list[MigrationContext] = []
    try:
        for name in db_names:
            await run_migrate(
                MigrationSettings(
                    connection_string=server_dsn(),
                    database=name,
                    out=str(folder),
                    use_transaction=False,
                )
            )
            opened.append(MigrationContext.open(server_dsn(), name))
        for context in opened:
            assert await _current_names(context) == ["003_c.py"]
    finally:
        for context in opened:
            await context.client.drop_database(context.database.name)
            await context.close()


def test_the_time_of_a_log_entry_has_the_utc_zone() -> None:
    stamp = MigrationLog(name="x", is_current=True).ts
    assert stamp.tzinfo is not None
    assert stamp.utcoffset() == timedelta(0)


async def test_an_entry_with_a_time_in_the_future_does_not_win(
    folder: Path, contexts: tuple[MigrationContext, MigrationContext]
) -> None:
    one, _ = contexts
    now = datetime.now(UTC)
    log = one.database[LOG_COLLECTION]
    await log.insert_one(
        {
            "name": "001_a.py",
            "is_current": True,
            "ts": now + timedelta(days=30),
        }
    )
    await log.insert_one({"name": "002_b.py", "is_current": True, "ts": now})

    node = await MigrationNode.build(folder, one)

    assert node.name == "002_b.py"


async def test_two_runs_at_the_same_time_write_into_their_own_database(
    contexts: tuple[MigrationContext, MigrationContext],
) -> None:
    class Forward:
        @free_fall_migration(document_models=[SharedNote])
        async def record(self, session: Any) -> None:
            await asyncio.sleep(0.2)
            await SharedNote(rank=1).insert(session=session)

    one, two = contexts
    await init_on(one.database, MigrationLog)
    await init_on(two.database, MigrationLog)
    root_one = MigrationNode("root", one)
    root_one.next_migration = MigrationNode(
        "001_shared.py", one, forward_class=Forward, prev_migration=root_one
    )
    root_two = MigrationNode("root", two)
    root_two.next_migration = MigrationNode(
        "001_shared.py", two, forward_class=Forward, prev_migration=root_two
    )

    await asyncio.gather(
        _run(root_one, _forward()), _run(root_two, _forward())
    )

    for context in contexts:
        rows = [
            row async for row in context.database[SHARED_COLLECTION].find({})
        ]
        assert len(rows) == 1
        assert rows[0]["rank"] == 1
        assert await _current_names(context) == ["001_shared.py"]


async def test_two_builds_at_the_same_time_read_their_own_log(
    folder: Path, contexts: tuple[MigrationContext, MigrationContext]
) -> None:
    one, two = contexts
    await one.database[LOG_COLLECTION].insert_one(
        {"name": "001_a.py", "is_current": True}
    )
    await two.database[LOG_COLLECTION].insert_one(
        {"name": "003_c.py", "is_current": True}
    )

    node_one, node_two = await asyncio.gather(
        MigrationNode.build(folder, one), MigrationNode.build(folder, two)
    )

    assert node_one.name == "001_a.py"
    assert node_two.name == "003_c.py"


async def test_build_reads_its_own_database_inside_another_bound_database(
    folder: Path, contexts: tuple[MigrationContext, MigrationContext]
) -> None:
    one, two = contexts
    await one.database[LOG_COLLECTION].insert_one(
        {"name": "001_a.py", "is_current": True}
    )
    await two.database[LOG_COLLECTION].insert_one(
        {"name": "003_c.py", "is_current": True}
    )
    await init_on(two.database, MigrationLog)

    with bound_database(two.database):
        node = await MigrationNode.build(folder, one)

    assert node.name == "001_a.py"
