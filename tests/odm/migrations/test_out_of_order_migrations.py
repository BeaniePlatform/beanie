"""Feature tests for out-of-order migration execution and applied-set tracking."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie.exceptions import MigrationError
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations import RunningDirections
from tests.support.database import (
    require_replica_set,
    scratch_database,
    server_dsn,
)

pytestmark = pytest.mark.feature

ZERO = "20261209_zero.py"
FIRST = "20261210_first.py"
SECOND = "20261212_second.py"
THIRD = "20261215_third.py"


def _field_migration(
    migration_name: str,
    field_name: str,
    value: str,
    *,
    include_forward: bool = True,
    include_backward: bool = True,
    fail_forward: bool = False,
) -> str:
    parts = [
        "from beanie import Document\n"
        "from beanie.migrations import free_fall_migration\n"
        "\n\n"
        "class Article(Document):\n"
        "    title: str\n"
        "\n"
        "    class Settings:\n"
        '        name = "articles"\n'
        "\n\n"
        "class RunAudit(Document):\n"
        "    migration_name: str\n"
        "    direction: str\n"
        "\n"
        "    class Settings:\n"
        '        name = "run_audit"\n'
    ]
    if include_forward:
        fail_line = (
            "        raise RuntimeError('boom')\n" if fail_forward else ""
        )
        parts.append(
            "\n\n"
            "class Forward:\n"
            "    @free_fall_migration(document_models=[Article, RunAudit])\n"
            "    async def apply(self, session):\n"
            "        await Article.get_pymongo_collection().update_many(\n"
            f"            {{}}, {{'$set': {{{field_name!r}: {value!r}}}}}, session=session\n"
            "        )\n"
            "        await RunAudit(\n"
            f"            migration_name={migration_name!r}, direction='forward'\n"
            "        ).insert(session=session)\n"
            f"{fail_line}"
        )
    if include_backward:
        parts.append(
            "\n\n"
            "class Backward:\n"
            "    @free_fall_migration(document_models=[Article, RunAudit])\n"
            "    async def revert(self, session):\n"
            "        await Article.get_pymongo_collection().update_many(\n"
            f"            {{}}, {{'$unset': {{{field_name!r}: ''}}}}, session=session\n"
            "        )\n"
            "        await RunAudit(\n"
            f"            migration_name={migration_name!r}, direction='backward'\n"
            "        ).insert(session=session)\n"
        )
    return "".join(parts)


def _settings(
    folder: Path,
    database_name: str,
    *,
    direction: RunningDirections = RunningDirections.FORWARD,
    distance: int = 0,
    use_transaction: bool = False,
    ignore_files: list[str] | None = None,
) -> MigrationSettings:
    return MigrationSettings(
        connection_string=server_dsn(),
        database=database_name,
        out=str(folder),
        direction=direction,
        distance=distance,
        use_transaction=use_transaction,
        ignore_files=ignore_files,
    )


async def _audit_entries(
    database: AsyncDatabase[Any],
) -> list[tuple[str, str]]:
    rows = await database["run_audit"].find({}).sort("_id").to_list()
    return [(row["migration_name"], row["direction"]) for row in rows]


async def _articles(database: AsyncDatabase[Any]) -> list[dict[str, Any]]:
    rows = (
        await database["articles"].find({}, {"_id": 0}).sort("title").to_list()
    )
    return rows


async def test_older_migration_added_after_newer_runs_without_rerunning_newer(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_forward") as database:
        await database["articles"].insert_one({"title": "launch"})

        await run_migrate(_settings(tmp_path, database.name))
        assert await _articles(database) == [
            {"title": "launch", "category": "news"}
        ]
        assert await _audit_entries(database) == [(SECOND, "forward")]

        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "launch-slug"), encoding="utf-8"
        )
        await run_migrate(_settings(tmp_path, database.name))
        assert await _articles(database) == [
            {"title": "launch", "category": "news", "slug": "launch-slug"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
        ]

        # Third forward run is a clean no-op: neither migration runs again.
        await run_migrate(_settings(tmp_path, database.name))
        assert await _articles(database) == [
            {"title": "launch", "category": "news", "slug": "launch-slug"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
        ]


async def test_multiple_older_migrations_run_in_sorted_order_with_distance(
    tmp_path: Path,
) -> None:
    (tmp_path / THIRD).write_text(
        _field_migration(THIRD, "region", "eu"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_distance") as database:
        await database["articles"].insert_one({"title": "guide"})

        await run_migrate(_settings(tmp_path, database.name))
        assert await _audit_entries(database) == [(THIRD, "forward")]

        (tmp_path / SECOND).write_text(
            _field_migration(SECOND, "category", "docs"), encoding="utf-8"
        )
        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "guide-slug"), encoding="utf-8"
        )

        # distance=1 runs the oldest unapplied migration first.
        await run_migrate(_settings(tmp_path, database.name, distance=1))
        assert await _articles(database) == [
            {"title": "guide", "region": "eu", "slug": "guide-slug"}
        ]
        assert await _audit_entries(database) == [
            (THIRD, "forward"),
            (FIRST, "forward"),
        ]

        # Next distance=1 runs the remaining unapplied migration.
        await run_migrate(_settings(tmp_path, database.name, distance=1))
        assert await _articles(database) == [
            {
                "title": "guide",
                "region": "eu",
                "slug": "guide-slug",
                "category": "docs",
            }
        ]
        assert await _audit_entries(database) == [
            (THIRD, "forward"),
            (FIRST, "forward"),
            (SECOND, "forward"),
        ]

        # Further forward run is a no-op.
        await run_migrate(_settings(tmp_path, database.name))
        assert await _audit_entries(database) == [
            (THIRD, "forward"),
            (FIRST, "forward"),
            (SECOND, "forward"),
        ]


async def test_backward_rolls_back_most_recently_applied_and_forward_reapplies(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_backward") as database:
        await database["articles"].insert_one({"title": "release"})

        await run_migrate(_settings(tmp_path, database.name))
        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "release-slug"), encoding="utf-8"
        )
        await run_migrate(_settings(tmp_path, database.name))

        # Roll back the most recently applied migration (FIRST).
        await run_migrate(
            _settings(
                tmp_path,
                database.name,
                direction=RunningDirections.BACKWARD,
                distance=1,
            )
        )
        assert await _articles(database) == [
            {"title": "release", "category": "news"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
        ]

        # Forward re-applies FIRST without re-running SECOND.
        await run_migrate(_settings(tmp_path, database.name))
        assert await _articles(database) == [
            {"title": "release", "category": "news", "slug": "release-slug"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
            (FIRST, "forward"),
        ]

        # Roll back all applied migrations in reverse applied order.
        await run_migrate(
            _settings(
                tmp_path,
                database.name,
                direction=RunningDirections.BACKWARD,
                distance=0,
            )
        )
        assert await _articles(database) == [{"title": "release"}]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
            (SECOND, "backward"),
        ]

        # Forward from clean state applies both in sorted filename order.
        await run_migrate(_settings(tmp_path, database.name))
        assert await _articles(database) == [
            {"title": "release", "category": "news", "slug": "release-slug"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
            (SECOND, "backward"),
            (FIRST, "forward"),
            (SECOND, "forward"),
        ]


async def test_three_migration_non_monotonic_backward_follows_reverse_applied_order(
    tmp_path: Path,
) -> None:
    """Apply THIRD, then FIRST, then SECOND: BACKWARD distance=2 must undo
    SECOND then FIRST (not SECOND then THIRD), leaving THIRD applied."""
    (tmp_path / THIRD).write_text(
        _field_migration(THIRD, "region", "eu"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_nonmono_back") as database:
        await database["articles"].insert_one({"title": "order"})

        await run_migrate(_settings(tmp_path, database.name))
        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "order-slug"), encoding="utf-8"
        )
        await run_migrate(_settings(tmp_path, database.name))
        (tmp_path / SECOND).write_text(
            _field_migration(SECOND, "category", "ops"), encoding="utf-8"
        )
        await run_migrate(_settings(tmp_path, database.name))

        assert await _audit_entries(database) == [
            (THIRD, "forward"),
            (FIRST, "forward"),
            (SECOND, "forward"),
        ]

        await run_migrate(
            _settings(
                tmp_path,
                database.name,
                direction=RunningDirections.BACKWARD,
                distance=2,
            )
        )
        assert await _articles(database) == [
            {"title": "order", "region": "eu"}
        ]
        assert await _audit_entries(database) == [
            (THIRD, "forward"),
            (FIRST, "forward"),
            (SECOND, "forward"),
            (SECOND, "backward"),
            (FIRST, "backward"),
        ]

        # Forward re-applies FIRST then SECOND in sorted order, keeping THIRD untouched.
        await run_migrate(_settings(tmp_path, database.name))
        assert await _articles(database) == [
            {
                "title": "order",
                "region": "eu",
                "slug": "order-slug",
                "category": "ops",
            }
        ]
        assert await _audit_entries(database) == [
            (THIRD, "forward"),
            (FIRST, "forward"),
            (SECOND, "forward"),
            (SECOND, "backward"),
            (FIRST, "backward"),
            (FIRST, "forward"),
            (SECOND, "forward"),
        ]


async def test_backward_skips_unapplied_older_file_in_folder(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_back_unapplied") as database:
        await database["articles"].insert_one({"title": "draft"})
        await run_migrate(_settings(tmp_path, database.name))

        # Add an older migration file that has never been applied.
        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "draft-slug"), encoding="utf-8"
        )

        # Rolling back all must undo only SECOND, never the unapplied FIRST.
        await run_migrate(
            _settings(
                tmp_path,
                database.name,
                direction=RunningDirections.BACKWARD,
                distance=0,
            )
        )
        assert await _articles(database) == [{"title": "draft"}]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (SECOND, "backward"),
        ]


async def test_legacy_log_with_historical_false_and_current_true(
    tmp_path: Path,
) -> None:
    """Legacy DB with [FIRST (is_current=False), SECOND (is_current=True)]
    must treat both FIRST and SECOND as applied and run only unapplied ZERO."""
    (tmp_path / ZERO).write_text(
        _field_migration(ZERO, "origin", "seed"), encoding="utf-8"
    )
    (tmp_path / FIRST).write_text(
        _field_migration(FIRST, "slug", "legacy-slug"), encoding="utf-8"
    )
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "legacy-cat"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_legacy_hist") as database:
        await database["articles"].insert_one(
            {
                "title": "legacy",
                "slug": "legacy-slug",
                "category": "legacy-cat",
            }
        )
        await database["migrations_log"].insert_many(
            [
                {
                    "name": FIRST,
                    "is_current": False,
                    "ts": datetime.now(tz=UTC),
                },
                {
                    "name": SECOND,
                    "is_current": True,
                    "ts": datetime.now(tz=UTC),
                },
            ]
        )

        await run_migrate(_settings(tmp_path, database.name))
        assert await _articles(database) == [
            {
                "title": "legacy",
                "origin": "seed",
                "slug": "legacy-slug",
                "category": "legacy-cat",
            }
        ]
        assert await _audit_entries(database) == [(ZERO, "forward")]


async def test_legacy_log_with_rolled_back_second_reapplies_second_and_older_zero(
    tmp_path: Path,
) -> None:
    """Legacy DB where SECOND was applied then rolled back to FIRST:
    [FIRST(False), SECOND(False), FIRST(True)]. Forward must run ZERO and
    SECOND, and must NOT re-run FIRST."""
    (tmp_path / ZERO).write_text(
        _field_migration(ZERO, "origin", "seed"), encoding="utf-8"
    )
    (tmp_path / FIRST).write_text(
        _field_migration(FIRST, "slug", "legacy-slug"), encoding="utf-8"
    )
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "reapplied-cat"),
        encoding="utf-8",
    )
    async with scratch_database("mig_ooo_legacy_rb") as database:
        await database["articles"].insert_one(
            {"title": "legacy", "slug": "legacy-slug"}
        )
        await database["migrations_log"].insert_many(
            [
                {
                    "name": FIRST,
                    "is_current": False,
                    "ts": datetime.now(tz=UTC),
                },
                {
                    "name": SECOND,
                    "is_current": False,
                    "ts": datetime.now(tz=UTC),
                },
                {
                    "name": FIRST,
                    "is_current": True,
                    "ts": datetime.now(tz=UTC),
                },
            ]
        )

        await run_migrate(_settings(tmp_path, database.name))
        assert await _articles(database) == [
            {
                "title": "legacy",
                "origin": "seed",
                "slug": "legacy-slug",
                "category": "reapplied-cat",
            }
        ]
        assert await _audit_entries(database) == [
            (ZERO, "forward"),
            (SECOND, "forward"),
        ]


async def test_legacy_log_with_all_rolled_back_entries_reapplies_first(
    tmp_path: Path,
) -> None:
    """Legacy DB where FIRST was rolled back completely ([FIRST(False)] with
    no is_current=True): SECOND runs first, then adding FIRST re-applies FIRST."""
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "fresh-cat"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_legacy_all_rb") as database:
        await database["articles"].insert_one({"title": "clean"})
        await database["migrations_log"].insert_one(
            {
                "name": FIRST,
                "is_current": False,
                "ts": datetime.now(tz=UTC),
            }
        )

        await run_migrate(_settings(tmp_path, database.name))
        assert await _audit_entries(database) == [(SECOND, "forward")]

        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "reapplied-slug"),
            encoding="utf-8",
        )
        await run_migrate(_settings(tmp_path, database.name))
        assert await _articles(database) == [
            {
                "title": "clean",
                "category": "fresh-cat",
                "slug": "reapplied-slug",
            }
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
        ]


async def test_ignore_files_refuses_unapplied_older_file_and_allows_applied_newer(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_ignore_fwd") as database:
        await database["articles"].insert_one({"title": "guard"})
        await run_migrate(_settings(tmp_path, database.name))

        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "guard-slug"), encoding="utf-8"
        )
        (tmp_path / THIRD).write_text(
            _field_migration(THIRD, "region", "us"), encoding="utf-8"
        )

        # Ignoring unapplied older FIRST must refuse BEFORE THIRD runs.
        with pytest.raises(MigrationError) as raised:
            await run_migrate(
                _settings(tmp_path, database.name, ignore_files=[FIRST])
            )
        assert FIRST in str(raised.value)
        assert "was skipped, so it cannot be run" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Run it again without --ignore-file for it, or choose another migration."
        )
        assert await _audit_entries(database) == [(SECOND, "forward")]
        assert await _articles(database) == [
            {"title": "guard", "category": "news"}
        ]

        # Ignoring already-applied SECOND succeeds and runs FIRST and THIRD.
        await run_migrate(
            _settings(tmp_path, database.name, ignore_files=[SECOND])
        )
        assert await _articles(database) == [
            {
                "title": "guard",
                "category": "news",
                "slug": "guard-slug",
                "region": "us",
            }
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (THIRD, "forward"),
        ]


async def test_backward_preflight_refuses_missing_backward_class_on_earlier_applied(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "news", include_backward=False),
        encoding="utf-8",
    )
    async with scratch_database("mig_ooo_no_back") as database:
        await database["articles"].insert_one({"title": "preflight"})
        await run_migrate(_settings(tmp_path, database.name))

        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "preflight-slug"),
            encoding="utf-8",
        )
        await run_migrate(_settings(tmp_path, database.name))

        # distance=2 reaches SECOND (no Backward class): must fail before undoing FIRST.
        with pytest.raises(MigrationError) as raised:
            await run_migrate(
                _settings(
                    tmp_path,
                    database.name,
                    direction=RunningDirections.BACKWARD,
                    distance=2,
                )
            )
        assert SECOND in str(raised.value)
        assert "has no Backward class" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Add a Backward class to the migration to undo it."
        )
        assert await _articles(database) == [
            {
                "title": "preflight",
                "category": "news",
                "slug": "preflight-slug",
            }
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
        ]

        # distance=1 only undoes FIRST, which has a Backward class.
        await run_migrate(
            _settings(
                tmp_path,
                database.name,
                direction=RunningDirections.BACKWARD,
                distance=1,
            )
        )
        assert await _articles(database) == [
            {"title": "preflight", "category": "news"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
        ]


async def test_backward_preflight_refuses_ignored_earlier_applied_file(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_ignore_back") as database:
        await database["articles"].insert_one({"title": "ignore-back"})
        await run_migrate(_settings(tmp_path, database.name))

        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "ignore-back-slug"),
            encoding="utf-8",
        )
        await run_migrate(_settings(tmp_path, database.name))

        # distance=0 tries to undo FIRST then SECOND; SECOND is ignored -> fail before undoing FIRST.
        with pytest.raises(MigrationError) as raised:
            await run_migrate(
                _settings(
                    tmp_path,
                    database.name,
                    direction=RunningDirections.BACKWARD,
                    distance=0,
                    ignore_files=[SECOND],
                )
            )
        assert SECOND in str(raised.value)
        assert "was skipped, so it cannot be undone" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Run it again without --ignore-file for it, or choose another migration."
        )
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
        ]

        # distance=1 only undoes FIRST, so ignoring SECOND is allowed.
        await run_migrate(
            _settings(
                tmp_path,
                database.name,
                direction=RunningDirections.BACKWARD,
                distance=1,
                ignore_files=[SECOND],
            )
        )
        assert await _articles(database) == [
            {"title": "ignore-back", "category": "news"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
        ]


async def test_missing_file_for_earlier_applied_migration_stops_both_directions(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_missing") as database:
        await database["articles"].insert_one({"title": "missing"})
        await run_migrate(_settings(tmp_path, database.name))

        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "missing-slug"), encoding="utf-8"
        )
        await run_migrate(_settings(tmp_path, database.name))

        # Remove earlier-applied SECOND while latest-applied FIRST stays on disk.
        (tmp_path / SECOND).unlink()
        (tmp_path / THIRD).write_text(
            _field_migration(THIRD, "region", "eu"), encoding="utf-8"
        )

        for direction in (
            RunningDirections.FORWARD,
            RunningDirections.BACKWARD,
        ):
            with pytest.raises(MigrationError) as raised:
                await run_migrate(
                    _settings(tmp_path, database.name, direction=direction)
                )
            assert SECOND in str(raised.value)
            assert str(tmp_path) in str(raised.value)
            assert raised.value.beanie_hint == (
                "Put the file back under that name, or fix the migration log."
            )

        # Neither THIRD ran forward nor FIRST ran backward.
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
        ]
        assert await _articles(database) == [
            {"title": "missing", "category": "news", "slug": "missing-slug"}
        ]


async def test_failed_out_of_order_migration_without_transaction_remains_unapplied(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_fail_notx") as database:
        await database["articles"].insert_one({"title": "retry"})
        await run_migrate(
            _settings(tmp_path, database.name, use_transaction=False)
        )

        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "partial", fail_forward=True),
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="boom"):
            await run_migrate(
                _settings(tmp_path, database.name, use_transaction=False)
            )

        # Fix FIRST and retry: FIRST runs now, SECOND is not re-run.
        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "fixed-slug"), encoding="utf-8"
        )
        await run_migrate(
            _settings(tmp_path, database.name, use_transaction=False)
        )
        assert await _articles(database) == [
            {"title": "retry", "category": "news", "slug": "fixed-slug"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (FIRST, "forward"),
        ]


@pytest.mark.replica_set
async def test_failed_out_of_order_migration_with_transaction_rolls_back_and_retries(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "tx-news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_fail_tx") as database:
        await require_replica_set(database.client)
        await database["articles"].insert_one({"title": "tx-retry"})
        await run_migrate(
            _settings(tmp_path, database.name, use_transaction=True)
        )

        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "rolled-back", fail_forward=True),
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="boom"):
            await run_migrate(
                _settings(tmp_path, database.name, use_transaction=True)
            )

        # Transaction rolled back FIRST's data and audit, keeping SECOND intact.
        assert await _articles(database) == [
            {"title": "tx-retry", "category": "tx-news"}
        ]
        assert await _audit_entries(database) == [(SECOND, "forward")]

        # Fix FIRST and retry: FIRST runs cleanly, SECOND is not re-run.
        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "tx-fixed-slug"), encoding="utf-8"
        )
        await run_migrate(
            _settings(tmp_path, database.name, use_transaction=True)
        )
        assert await _articles(database) == [
            {
                "title": "tx-retry",
                "category": "tx-news",
                "slug": "tx-fixed-slug",
            }
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
        ]


async def test_older_backward_only_migration_added_after_newer_is_tracked(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_no_fwd") as database:
        await database["articles"].insert_one(
            {"title": "back-only", "slug": "existing"}
        )
        await run_migrate(_settings(tmp_path, database.name))

        # Add an older migration with only a Backward class (no Forward class).
        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "unused", include_forward=False),
            encoding="utf-8",
        )
        await run_migrate(_settings(tmp_path, database.name))
        assert await _audit_entries(database) == [(SECOND, "forward")]

        # Rolling back distance=1 must undo FIRST (the most recently applied), not SECOND.
        await run_migrate(
            _settings(
                tmp_path,
                database.name,
                direction=RunningDirections.BACKWARD,
                distance=1,
            )
        )
        assert await _articles(database) == [
            {"title": "back-only", "category": "news"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "backward"),
        ]


@pytest.mark.replica_set
async def test_out_of_order_forward_and_backward_with_transactions(
    tmp_path: Path,
) -> None:
    (tmp_path / SECOND).write_text(
        _field_migration(SECOND, "category", "tx-news"), encoding="utf-8"
    )
    async with scratch_database("mig_ooo_tx") as database:
        await require_replica_set(database.client)
        await database["articles"].insert_one({"title": "atomic"})

        await run_migrate(
            _settings(tmp_path, database.name, use_transaction=True)
        )
        (tmp_path / FIRST).write_text(
            _field_migration(FIRST, "slug", "atomic-slug"), encoding="utf-8"
        )
        await run_migrate(
            _settings(tmp_path, database.name, use_transaction=True)
        )
        assert await _articles(database) == [
            {"title": "atomic", "category": "tx-news", "slug": "atomic-slug"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
        ]

        await run_migrate(
            _settings(
                tmp_path,
                database.name,
                direction=RunningDirections.BACKWARD,
                distance=1,
                use_transaction=True,
            )
        )
        assert await _articles(database) == [
            {"title": "atomic", "category": "tx-news"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
        ]

        await run_migrate(
            _settings(tmp_path, database.name, use_transaction=True)
        )
        assert await _articles(database) == [
            {"title": "atomic", "category": "tx-news", "slug": "atomic-slug"}
        ]
        assert await _audit_entries(database) == [
            (SECOND, "forward"),
            (FIRST, "forward"),
            (FIRST, "backward"),
            (FIRST, "forward"),
        ]
