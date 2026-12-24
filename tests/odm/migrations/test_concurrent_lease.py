"""Feature tests for atomic MongoDB lease/lock mutual exclusion during migration runs."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pymongo import AsyncMongoClient

from beanie.exceptions import BeanieError, MigrationError
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations._database import MigrationContext
from beanie.migrations._lease import MigrationLease
from beanie.migrations._models import RunningDirections, RunningMode
from beanie.migrations._runner import MigrationNode
from tests.support.database import (
    require_replica_set,
    scratch_database,
    server_dsn,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

LOCK_COLLECTION = "_beanie_migrations_lock"
LOCK_ID = "migration_run"
LOG_COLLECTION = "migrations_log"
FORWARD = RunningMode(direction=RunningDirections.FORWARD, distance=0)


def _gated_seed_migration(
    database_name: str,
    entered: Path,
    release: Path,
    *,
    max_wait_seconds: float = 5.0,
) -> str:
    return (
        "import asyncio\n"
        "import time\n"
        "from pathlib import Path\n"
        "from beanie.migrations import free_fall_migration\n\n\n"
        "class Forward:\n"
        "    @free_fall_migration(document_models=[])\n"
        "    async def seed_once(self, session):\n"
        f"        entered = Path({str(entered)!r})\n"
        f"        release = Path({str(release)!r})\n"
        "        entered.write_text('entered', encoding='utf-8')\n"
        f"        deadline = time.monotonic() + {max_wait_seconds!r}\n"
        "        while not release.exists() and time.monotonic() < deadline:\n"
        "            await asyncio.sleep(0.01)\n"
        f"        col = session.client[{database_name!r}]['seed_items']\n"
        "        await col.insert_one({'kind': 'seed'}, session=session)\n"
    )


def _gated_iterative_migration(
    entered: Path,
    release: Path,
    *,
    max_wait_seconds: float = 5.0,
) -> str:
    return (
        "import asyncio\n"
        "import time\n"
        "from pathlib import Path\n"
        "from beanie import Document\n"
        "from beanie.migrations import iterative_migration\n\n\n"
        "class OldRecord(Document):\n"
        "    label: str\n\n"
        "    class Settings:\n"
        "        name = 'iterative_records'\n\n\n"
        "class Record(Document):\n"
        "    title: str\n\n"
        "    class Settings:\n"
        "        name = 'iterative_records'\n\n\n"
        "class Forward:\n"
        "    @iterative_migration()\n"
        "    async def rename_label(\n"
        "        self, input_document: OldRecord, output_document: Record\n"
        "    ):\n"
        f"        entered = Path({str(entered)!r})\n"
        f"        release = Path({str(release)!r})\n"
        "        if not entered.exists():\n"
        "            entered.write_text('entered', encoding='utf-8')\n"
        f"        deadline = time.monotonic() + {max_wait_seconds!r}\n"
        "        while not release.exists() and time.monotonic() < deadline:\n"
        "            await asyncio.sleep(0.01)\n"
        "        output_document.title = input_document.label\n"
    )


def _sleeping_seed_migration(database_name: str, sleep_seconds: float) -> str:
    return (
        "import asyncio\n"
        "from beanie.migrations import free_fall_migration\n\n\n"
        "class Forward:\n"
        "    @free_fall_migration(document_models=[])\n"
        "    async def seed_once(self, session):\n"
        f"        await asyncio.sleep({sleep_seconds!r})\n"
        f"        col = session.client[{database_name!r}]['seed_items']\n"
        "        await col.insert_one({'kind': 'seed'}, session=session)\n\n\n"
        "class Backward:\n"
        "    @free_fall_migration(document_models=[])\n"
        "    async def unseed(self, session):\n"
        f"        col = session.client[{database_name!r}]['seed_items']\n"
        "        await col.delete_many({}, session=session)\n"
    )


def _assert_clean_lease_error(
    error: MigrationError, *, expected_owner: str | None = None
) -> None:
    assert isinstance(error, BeanieError)
    text = str(error)
    text_lower = text.lower()
    assert "WriteConflict" not in text
    assert "$clusterTime" not in text
    assert "migration" in text_lower
    assert "lease" in text_lower or "lock" in text_lower
    assert any(
        word in text_lower
        for word in ("already", "held", "in progress", "running", "active")
    )
    if expected_owner is not None:
        assert expected_owner in text
    else:
        assert (
            "held by" in text_lower
            or "owner" in text_lower
            or LOCK_COLLECTION in text
        )
    assert error.beanie_hint is not None
    hint_lower = error.beanie_hint.lower()
    assert "wait" in hint_lower
    assert any(
        word in hint_lower for word in ("finish", "expire", "lease", "lock")
    )


async def _wait_for_file(path: Path, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not path.exists():
        if loop.time() >= deadline:
            raise TimeoutError(f"Timed out waiting for {path}")
        await asyncio.sleep(0.01)


async def test_concurrent_run_without_transaction_fails_fast_and_avoids_duplicate_seed(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    entered = tmp_path / "entered"
    release = tmp_path / "release"

    async with scratch_database("mig_lease_notx") as database:
        (migrations_dir / "20260101000000_seed.py").write_text(
            _gated_seed_migration(database.name, entered, release),
            encoding="utf-8",
        )
        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=False,
        )

        first_run = asyncio.create_task(run_migrate(settings))
        try:
            await _wait_for_file(entered)
            with pytest.raises(MigrationError) as caught:
                await run_migrate(settings)
            _assert_clean_lease_error(caught.value)
        finally:
            release.write_text("go", encoding="utf-8")
            await first_run

        assert await database["seed_items"].count_documents({}) == 1
        current_logs = (
            await database[LOG_COLLECTION].find({"is_current": True}).to_list()
        )
        assert len(current_logs) == 1
        assert current_logs[0]["name"] == "20260101000000_seed.py"
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )

        # A subsequent run succeeds as a no-op once the lease is released.
        await run_migrate(settings)
        assert await database["seed_items"].count_documents({}) == 1


@pytest.mark.replica_set
async def test_concurrent_run_with_transaction_fails_fast_and_preserves_iterative_rows(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    entered = tmp_path / "entered"
    release = tmp_path / "release"

    async with scratch_database("mig_lease_tx") as database:
        await require_replica_set(database.client)
        await database["iterative_records"].insert_many(
            [{"label": f"item-{index}"} for index in range(5)]
        )
        (migrations_dir / "20260101000000_rename.py").write_text(
            _gated_iterative_migration(entered, release),
            encoding="utf-8",
        )
        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=True,
        )

        first_run = asyncio.create_task(run_migrate(settings))
        try:
            await _wait_for_file(entered)
            with pytest.raises(MigrationError) as caught:
                await run_migrate(settings)
            _assert_clean_lease_error(caught.value)
        finally:
            release.write_text("go", encoding="utf-8")
            await first_run

        rows = await database["iterative_records"].find({}).to_list()
        assert len(rows) == 5
        assert {row["title"] for row in rows} == {
            f"item-{index}" for index in range(5)
        }
        assert all("label" not in row for row in rows)
        current_logs = (
            await database[LOG_COLLECTION].find({"is_current": True}).to_list()
        )
        assert len(current_logs) == 1
        assert current_logs[0]["name"] == "20260101000000_rename.py"
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )


async def test_simultaneous_runs_without_transaction_serialize_to_one_winner(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    async with scratch_database("mig_race_notx") as database:
        (migrations_dir / "20260101000000_seed.py").write_text(
            _sleeping_seed_migration(database.name, 0.2),
            encoding="utf-8",
        )
        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=False,
        )

        results = await asyncio.gather(
            run_migrate(settings),
            run_migrate(settings),
            return_exceptions=True,
        )
        successes = [item for item in results if item is None]
        errors = [item for item in results if isinstance(item, MigrationError)]
        assert len(successes) == 1, f"Expected 1 winner, got {results!r}"
        assert len(errors) == 1, f"Expected 1 MigrationError, got {results!r}"
        _assert_clean_lease_error(errors[0])

        assert await database["seed_items"].count_documents({}) == 1
        current_logs = (
            await database[LOG_COLLECTION].find({"is_current": True}).to_list()
        )
        assert len(current_logs) == 1
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )


@pytest.mark.replica_set
async def test_simultaneous_runs_with_transaction_serialize_to_one_winner(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    async with scratch_database("mig_race_tx") as database:
        await require_replica_set(database.client)
        (migrations_dir / "20260101000000_seed.py").write_text(
            _sleeping_seed_migration(database.name, 0.2),
            encoding="utf-8",
        )
        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=True,
        )

        results = await asyncio.gather(
            run_migrate(settings),
            run_migrate(settings),
            return_exceptions=True,
        )
        successes = [item for item in results if item is None]
        errors = [item for item in results if isinstance(item, MigrationError)]
        assert len(successes) == 1, f"Expected 1 winner, got {results!r}"
        assert len(errors) == 1, f"Expected 1 MigrationError, got {results!r}"
        _assert_clean_lease_error(errors[0])

        assert await database["seed_items"].count_documents({}) == 1
        current_logs = (
            await database[LOG_COLLECTION].find({"is_current": True}).to_list()
        )
        assert len(current_logs) == 1
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )


async def test_lease_is_released_when_migration_raises(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    observed_file = tmp_path / "observed_lock.txt"

    async with scratch_database("mig_lease_err") as database:
        failing_code = (
            "from pathlib import Path\n"
            "from beanie.migrations import free_fall_migration\n\n\n"
            "class Forward:\n"
            "    @free_fall_migration(document_models=[])\n"
            "    async def fail_midway(self, session):\n"
            f"        lock = await session.client[{database.name!r}][{LOCK_COLLECTION!r}].find_one({{'_id': {LOCK_ID!r}}})\n"
            f"        Path({str(observed_file)!r}).write_text('held' if lock else 'missing', encoding='utf-8')\n"
            "        raise RuntimeError('migration boom')\n"
        )
        migration_file = migrations_dir / "20260101000000_fail.py"
        migration_file.write_text(failing_code, encoding="utf-8")

        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=False,
        )
        with pytest.raises(RuntimeError, match="migration boom"):
            await run_migrate(settings)

        assert observed_file.read_text(encoding="utf-8") == "held"
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )

        # Fixing the migration allows an immediate retry without waiting for TTL.
        migration_file.write_text(
            _sleeping_seed_migration(database.name, 0.0), encoding="utf-8"
        )
        await run_migrate(settings)
        assert await database["seed_items"].count_documents({}) == 1
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )


@pytest.mark.replica_set
async def test_lease_is_released_when_migration_raises_in_transaction(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    observed_file = tmp_path / "observed_lock_tx.txt"

    async with scratch_database("mig_lease_err_tx") as database:
        await require_replica_set(database.client)
        failing_code = (
            "from pathlib import Path\n"
            "from beanie.migrations import free_fall_migration\n\n\n"
            "class Forward:\n"
            "    @free_fall_migration(document_models=[])\n"
            "    async def fail_midway(self, session):\n"
            f"        col = session.client[{database.name!r}]['seed_items']\n"
            "        await col.insert_one({'kind': 'uncommitted'}, session=session)\n"
            f"        lock = await session.client[{database.name!r}][{LOCK_COLLECTION!r}].find_one({{'_id': {LOCK_ID!r}}})\n"
            f"        Path({str(observed_file)!r}).write_text('held' if lock else 'missing', encoding='utf-8')\n"
            "        raise RuntimeError('tx migration boom')\n"
        )
        migration_file = migrations_dir / "20260101000000_fail_tx.py"
        migration_file.write_text(failing_code, encoding="utf-8")

        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=True,
        )
        with pytest.raises(RuntimeError, match="tx migration boom"):
            await run_migrate(settings)

        assert observed_file.read_text(encoding="utf-8") == "held"
        assert await database["seed_items"].count_documents({}) == 0
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )

        # Immediate retry after rollback succeeds without waiting for TTL.
        migration_file.write_text(
            _sleeping_seed_migration(database.name, 0.0), encoding="utf-8"
        )
        await run_migrate(settings)
        assert await database["seed_items"].count_documents({}) == 1
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )


async def test_stale_lease_is_taken_over_and_cleaned_up(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    async with scratch_database("mig_lease_stale") as database:
        await database[LOCK_COLLECTION].insert_one(
            {
                "_id": LOCK_ID,
                "owner": "crashed-host:99999:dead",
                "expires_at": datetime(2020, 1, 1, tzinfo=UTC),
            }
        )
        (migrations_dir / "20260101000000_seed.py").write_text(
            _sleeping_seed_migration(database.name, 0.0),
            encoding="utf-8",
        )
        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=False,
        )

        await run_migrate(settings)

        assert await database["seed_items"].count_documents({}) == 1
        current_logs = (
            await database[LOG_COLLECTION].find({"is_current": True}).to_list()
        )
        assert len(current_logs) == 1
        assert current_logs[0]["name"] == "20260101000000_seed.py"
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )


async def test_simultaneous_runs_on_stale_lease_serialize_to_one_winner(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    async with scratch_database("mig_stale_race") as database:
        await database[LOCK_COLLECTION].insert_one(
            {
                "_id": LOCK_ID,
                "owner": "crashed-host:99999:dead",
                "expires_at": datetime(2020, 1, 1, tzinfo=UTC),
            }
        )
        (migrations_dir / "20260101000000_seed.py").write_text(
            _sleeping_seed_migration(database.name, 0.2),
            encoding="utf-8",
        )
        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=False,
        )

        results = await asyncio.gather(
            run_migrate(settings),
            run_migrate(settings),
            return_exceptions=True,
        )
        successes = [item for item in results if item is None]
        errors = [item for item in results if isinstance(item, MigrationError)]
        assert len(successes) == 1, f"Expected 1 winner, got {results!r}"
        assert len(errors) == 1, f"Expected 1 MigrationError, got {results!r}"
        _assert_clean_lease_error(errors[0])

        assert await database["seed_items"].count_documents({}) == 1
        current_logs = (
            await database[LOG_COLLECTION].find({"is_current": True}).to_list()
        )
        assert len(current_logs) == 1
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )


async def test_fresh_lease_blocks_run_and_is_not_deleted_by_contender(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    async with scratch_database("mig_lease_fresh") as database:
        active_owner = "active-host:4242:live"
        expires = datetime.now(UTC) + timedelta(minutes=5)
        await database[LOCK_COLLECTION].insert_one(
            {
                "_id": LOCK_ID,
                "owner": active_owner,
                "expires_at": expires,
            }
        )
        (migrations_dir / "20260101000000_seed.py").write_text(
            _sleeping_seed_migration(database.name, 0.0),
            encoding="utf-8",
        )
        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=False,
        )

        with pytest.raises(MigrationError) as caught:
            await run_migrate(settings)
        _assert_clean_lease_error(caught.value, expected_owner=active_owner)

        # Nothing ran and the other owner's lease document is untouched.
        assert await database["seed_items"].count_documents({}) == 0
        assert await database[LOG_COLLECTION].count_documents({}) == 0
        still_held = await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID})
        assert still_held is not None
        assert still_held["owner"] == active_owner


async def test_backward_run_fails_fast_when_fresh_lease_is_held(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    async with scratch_database("mig_lease_back") as database:
        (migrations_dir / "20260101000000_seed.py").write_text(
            _sleeping_seed_migration(database.name, 0.0),
            encoding="utf-8",
        )
        forward_settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            direction=RunningDirections.FORWARD,
            use_transaction=False,
        )
        await run_migrate(forward_settings)
        assert await database["seed_items"].count_documents({}) == 1

        active_owner = "active-host:5151:back"
        await database[LOCK_COLLECTION].insert_one(
            {
                "_id": LOCK_ID,
                "owner": active_owner,
                "expires_at": datetime.now(UTC) + timedelta(minutes=5),
            }
        )
        backward_settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            direction=RunningDirections.BACKWARD,
            use_transaction=False,
        )
        with pytest.raises(MigrationError) as caught:
            await run_migrate(backward_settings)
        _assert_clean_lease_error(caught.value, expected_owner=active_owner)

        # Backward migration did not execute and the active lease is untouched.
        assert await database["seed_items"].count_documents({}) == 1
        current_logs = (
            await database[LOG_COLLECTION].find({"is_current": True}).to_list()
        )
        assert len(current_logs) == 1
        assert current_logs[0]["name"] == "20260101000000_seed.py"
        still_held = await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID})
        assert still_held is not None
        assert still_held["owner"] == active_owner


async def test_noop_run_fails_fast_when_fresh_lease_is_held(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    async with scratch_database("mig_lease_noop") as database:
        active_owner = "active-host:6161:noop"
        await database[LOCK_COLLECTION].insert_one(
            {
                "_id": LOCK_ID,
                "owner": active_owner,
                "expires_at": datetime.now(UTC) + timedelta(minutes=5),
            }
        )
        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=False,
        )
        with pytest.raises(MigrationError) as caught:
            await run_migrate(settings)
        _assert_clean_lease_error(caught.value, expected_owner=active_owner)

        still_held = await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID})
        assert still_held is not None
        assert still_held["owner"] == active_owner


async def test_owner_scoped_release_does_not_delete_new_owners_lease(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    entered = tmp_path / "entered"
    release = tmp_path / "release"

    async with scratch_database("mig_lease_own_rel") as database:
        (migrations_dir / "20260101000000_seed.py").write_text(
            _gated_seed_migration(database.name, entered, release),
            encoding="utf-8",
        )
        settings = MigrationSettings(
            connection_string=server_dsn(),
            database=database.name,
            out=str(migrations_dir),
            use_transaction=False,
        )

        first_run = asyncio.create_task(run_migrate(settings))
        new_owner = "takeover-host:7777:new"
        new_expiry = datetime.now(UTC) + timedelta(minutes=10)
        try:
            await _wait_for_file(entered)
            initial_lock = await database[LOCK_COLLECTION].find_one(
                {"_id": LOCK_ID}
            )
            assert initial_lock is not None

            # Simulate another runner taking over the lease while first_run is paused.
            await database[LOCK_COLLECTION].replace_one(
                {"_id": LOCK_ID},
                {
                    "_id": LOCK_ID,
                    "owner": new_owner,
                    "expires_at": new_expiry,
                },
            )
        finally:
            release.write_text("go", encoding="utf-8")
            with contextlib.suppress(MigrationError):
                await first_run

        still_held = await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID})
        assert still_held is not None
        assert still_held["owner"] == new_owner


async def test_owner_scoped_heartbeat_does_not_overwrite_new_owners_lease(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    entered = tmp_path / "entered"
    release = tmp_path / "release"

    async with scratch_database("mig_lease_own_hb") as database:
        (migrations_dir / "20260101000000_long.py").write_text(
            _gated_seed_migration(
                database.name, entered, release, max_wait_seconds=5.0
            ),
            encoding="utf-8",
        )
        context = MigrationContext(client=database.client, database=database)
        root = await MigrationNode.build(migrations_dir, context)

        first_run = asyncio.create_task(
            root.run(
                mode=FORWARD,
                allow_index_dropping=False,
                use_transaction=False,
                lease_seconds=0.6,
            )
        )
        new_owner = "takeover-host:8888:new"
        new_expiry = (datetime.now(UTC) + timedelta(minutes=10)).replace(
            microsecond=0
        )
        try:
            await _wait_for_file(entered)
            initial_lock = await database[LOCK_COLLECTION].find_one(
                {"_id": LOCK_ID}
            )
            assert initial_lock is not None

            await database[LOCK_COLLECTION].replace_one(
                {"_id": LOCK_ID},
                {
                    "_id": LOCK_ID,
                    "owner": new_owner,
                    "expires_at": new_expiry,
                },
            )
            # Wait past at least one heartbeat renewal interval (lease_seconds / 3 = 0.2s).
            await asyncio.sleep(0.45)
        finally:
            release.write_text("go", encoding="utf-8")
            with contextlib.suppress(MigrationError):
                await first_run

        still_held = await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID})
        assert still_held is not None
        assert still_held["owner"] == new_owner
        stored_expiry = still_held["expires_at"]
        if stored_expiry.tzinfo is None:
            stored_expiry = stored_expiry.replace(tzinfo=UTC)
        assert abs((stored_expiry - new_expiry).total_seconds()) < 1.0


async def test_heartbeat_extends_lease_during_long_migration(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    entered = tmp_path / "entered"
    release = tmp_path / "release"

    async with scratch_database("mig_lease_hb") as database:
        (migrations_dir / "20260101000000_long.py").write_text(
            _gated_seed_migration(
                database.name, entered, release, max_wait_seconds=5.0
            ),
            encoding="utf-8",
        )
        context = MigrationContext(client=database.client, database=database)
        root = await MigrationNode.build(migrations_dir, context)

        first_run = asyncio.create_task(
            root.run(
                mode=FORWARD,
                allow_index_dropping=False,
                use_transaction=False,
                lease_seconds=0.6,
            )
        )
        try:
            await _wait_for_file(entered)
            initial_lock = await database[LOCK_COLLECTION].find_one(
                {"_id": LOCK_ID}
            )
            assert initial_lock is not None
            initial_expiry = initial_lock["expires_at"]

            # Wait past the initial 0.6s TTL; heartbeat must have renewed it.
            await asyncio.sleep(0.75)
            renewed_lock = await database[LOCK_COLLECTION].find_one(
                {"_id": LOCK_ID}
            )
            assert renewed_lock is not None
            assert renewed_lock["owner"] == initial_lock["owner"]
            assert renewed_lock["expires_at"] > initial_expiry

            # A contender arriving past the original TTL is still rejected.
            contender_settings = MigrationSettings(
                connection_string=server_dsn(),
                database=database.name,
                out=str(migrations_dir),
                use_transaction=False,
            )
            with pytest.raises(MigrationError) as caught:
                await run_migrate(contender_settings)
            _assert_clean_lease_error(caught.value)
        finally:
            release.write_text("go", encoding="utf-8")
            await first_run

        assert await database["seed_items"].count_documents({}) == 1
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )


async def test_stale_build_refreshes_log_after_acquiring_lease(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    async with scratch_database("mig_stale_build") as database:
        (migrations_dir / "20260101000000_seed.py").write_text(
            _sleeping_seed_migration(database.name, 0.0),
            encoding="utf-8",
        )
        context_a = MigrationContext(client=database.client, database=database)
        context_b = MigrationContext(client=database.client, database=database)
        root_a = await MigrationNode.build(migrations_dir, context_a)
        root_b = await MigrationNode.build(migrations_dir, context_b)

        await root_a.run(
            mode=FORWARD,
            allow_index_dropping=False,
            use_transaction=False,
        )
        # root_b was built before root_a ran; after acquiring the lease it must
        # see the updated migrations_log and not re-apply the migration.
        await root_b.run(
            mode=FORWARD,
            allow_index_dropping=False,
            use_transaction=False,
        )

        assert await database["seed_items"].count_documents({}) == 1
        current_logs = (
            await database[LOG_COLLECTION].find({"is_current": True}).to_list()
        )
        assert len(current_logs) == 1
        assert current_logs[0]["name"] == "20260101000000_seed.py"


@pytest.mark.parametrize(
    "bad_seconds", [0, -5, False, float("nan"), float("inf")]
)
async def test_invalid_lease_seconds_raises_migration_error(
    bad_seconds: float | bool,
) -> None:
    async with scratch_database("mig_lease_bad_ttl") as database:
        with pytest.raises(MigrationError, match="lease_seconds") as caught:
            MigrationLease(database, lease_seconds=bad_seconds)
        assert caught.value.beanie_hint is not None
        assert "lease_seconds" in caught.value.beanie_hint


async def test_release_before_acquire_and_double_release_are_idempotent() -> (
    None
):
    async with scratch_database("mig_lease_idemp") as database:
        lease = MigrationLease(database, lease_seconds=10.0)
        await lease.release()
        await lease.acquire()
        await lease.release()
        await lease.release()
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )


async def test_heartbeat_retries_after_transient_pymongo_error_and_release_logs_failure(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    entered = tmp_path / "entered"
    release = tmp_path / "release"

    async with scratch_database("mig_lease_fp") as database:
        client: AsyncMongoClient[dict[str, object]] = AsyncMongoClient(
            server_dsn(),
            appName=unique_app_name(),
            serverSelectionTimeoutMS=5000,
            socketTimeoutMS=10000,
        )
        try:
            fp_db = client[database.name]
            (migrations_dir / "20260101000000_long.py").write_text(
                _gated_seed_migration(
                    database.name, entered, release, max_wait_seconds=20.0
                ),
                encoding="utf-8",
            )
            context = MigrationContext(client=client, database=fp_db)
            root = await MigrationNode.build(migrations_dir, context)

            first_run = asyncio.create_task(
                root.run(
                    mode=FORWARD,
                    allow_index_dropping=False,
                    use_transaction=False,
                    lease_seconds=0.6,
                )
            )
            try:
                await _wait_for_file(entered)
                initial_lock = await database[LOCK_COLLECTION].find_one(
                    {"_id": LOCK_ID}
                )
                assert initial_lock is not None
                initial_expiry = initial_lock["expires_at"]

                # Fail one heartbeat renewal, then allow subsequent renewals to succeed.
                with caplog.at_level("WARNING", logger="beanie.migrations._lease"):
                    async with failpoint(
                        client,
                        mode={"times": 1},
                        data={
                            "failCommands": ["findAndModify"],
                            "errorCode": 2,
                        },
                    ):
                        deadline = asyncio.get_running_loop().time() + 10.0
                        renewed_lock = None
                        while asyncio.get_running_loop().time() < deadline:
                            candidate = await database[
                                LOCK_COLLECTION
                            ].find_one({"_id": LOCK_ID})
                            if (
                                candidate is not None
                                and candidate["expires_at"] > initial_expiry
                            ):
                                renewed_lock = candidate
                                break
                            await asyncio.sleep(0.05)

                    assert renewed_lock is not None
                    assert renewed_lock["expires_at"] > initial_expiry

                    # Fail the delete on release: run still completes without masking.
                    async with failpoint(
                        client,
                        mode={"times": 1},
                        data={"failCommands": ["delete"], "errorCode": 2},
                    ):
                        release.write_text("go", encoding="utf-8")
                        await asyncio.wait_for(first_run, timeout=15.0)
            finally:
                release.write_text("go", encoding="utf-8")
                if not first_run.done():
                    try:
                        await asyncio.wait_for(first_run, timeout=5.0)
                    except TimeoutError:
                        first_run.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await first_run

            assert await database["seed_items"].count_documents({}) == 1
            messages = [record.getMessage() for record in caplog.records]
            assert any(
                "Migration lease heartbeat failed" in message
                for message in messages
            )
            assert any(
                "Migration lease could not be released" in message
                for message in messages
            )
        finally:
            await client.close()
            await asyncio.sleep(0)


async def test_stale_build_detects_missing_applied_file_after_acquiring_lease(
    tmp_path: Path,
) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    async with scratch_database("mig_stale_missing") as database:
        (migrations_dir / "20260101000000_seed.py").write_text(
            _sleeping_seed_migration(database.name, 0.0),
            encoding="utf-8",
        )
        context = MigrationContext(client=database.client, database=database)
        root = await MigrationNode.build(migrations_dir, context)

        # Simulate another runner applying a file that this runner does not have.
        await database[LOG_COLLECTION].insert_one(
            {
                "is_current": True,
                "name": "20260102000000_other.py",
                "applied": ["20260102000000_other.py"],
                "ts": datetime.now(UTC),
            }
        )

        with pytest.raises(MigrationError, match=r"20260102000000_other\.py"):
            await root.run(
                mode=FORWARD,
                allow_index_dropping=False,
                use_transaction=False,
            )
        assert (
            await database[LOCK_COLLECTION].find_one({"_id": LOCK_ID}) is None
        )
