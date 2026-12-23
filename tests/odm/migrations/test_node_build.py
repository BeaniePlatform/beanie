"""MigrationNode.build: file discovery, module loading, log resolution, and skipping."""

import importlib.util
import logging
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

import beanie.executors.migrate as migrate_module
from beanie.exceptions import MigrationError, MigrationFolderNotFoundError
from beanie.migrations._database import MigrationContext
from beanie.migrations._models import RunningDirections, RunningMode
from beanie.migrations._runner import MigrationNode, _classes_of
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature

FORWARD_ONLY = "class Forward:\n    pass\n"
BOTH = "class Forward:\n    pass\n\n\nclass Backward:\n    pass\n"
BROKEN_SYNTAX = "def (:\n"
BROKEN_RUN = "raise ImportError('no such thing here')\n"


@pytest.fixture
async def context() -> AsyncIterator[MigrationContext]:
    db_name = unique_database_name("node_build")
    ctx = MigrationContext.open(server_dsn(), db_name)
    await ctx.client.admin.command("ping")
    try:
        yield ctx
    finally:
        await ctx.client.drop_database(db_name)
        await ctx.close()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path


def _put(folder: Path, name: str, text: str = BOTH) -> Path:
    file = folder / name
    file.write_text(text, encoding="utf-8")
    return file


async def _seed_log(
    context: MigrationContext,
    *names: str,
    is_current: bool = True,
    ts: datetime | None = None,
) -> None:
    collection = context.database["migrations_log"]
    for name in names:
        await collection.insert_one(
            {
                "is_current": is_current,
                "name": name,
                "ts": ts if ts is not None else datetime.now(tz=UTC),
            }
        )


def _chain(node: MigrationNode | None) -> list[str]:
    names: list[str] = []
    while node is not None:
        names.append(node.name)
        node = node.next_migration
    return names


def _forward(distance: int = 0) -> RunningMode:
    return RunningMode(direction=RunningDirections.FORWARD, distance=distance)


def _backward(distance: int = 0) -> RunningMode:
    return RunningMode(direction=RunningDirections.BACKWARD, distance=distance)


async def _run(node: MigrationNode, mode: RunningMode) -> None:
    await node.run(mode, allow_index_dropping=False, use_transaction=False)


async def _log_names(context: MigrationContext) -> list[tuple[str, bool]]:
    collection = context.database["migrations_log"]
    entries = [doc async for doc in collection.find({}).sort("_id")]
    return [(entry["name"], entry["is_current"]) for entry in entries]


class TestFiles:
    async def test_missing_folder(
        self, folder: Path, context: MigrationContext
    ) -> None:
        gone = folder / "nothing_here"
        with pytest.raises(MigrationFolderNotFoundError) as raised:
            await MigrationNode.build(gone, context)
        assert str(gone) in str(raised.value)
        assert raised.value.beanie_hint is not None
        assert "migrations new --create" in raised.value.beanie_hint
        assert await _log_names(context) == []

    async def test_empty_folder_has_only_the_start_node(
        self, folder: Path, context: MigrationContext
    ) -> None:
        root = await MigrationNode.build(folder, context)
        assert root.name == "root"
        assert root.forward_class is None
        assert root.backward_class is None
        assert root.next_migration is None
        assert root.prev_migration is None

    async def test_order_is_by_file_name_as_text(
        self, folder: Path, context: MigrationContext
    ) -> None:
        for name in ("b_two.py", "a_one.py", "c_three.py", "B_upper.py"):
            _put(folder, name)
        root = await MigrationNode.build(folder, context)
        assert _chain(root) == [
            "root",
            "B_upper.py",
            "a_one.py",
            "b_two.py",
            "c_three.py",
        ]

    async def test_numbers_are_not_interpreted(
        self, folder: Path, context: MigrationContext
    ) -> None:
        for name in ("10_ten.py", "9_nine.py", "2_two.py"):
            _put(folder, name)
        root = await MigrationNode.build(folder, context)
        assert _chain(root)[1:] == ["10_ten.py", "2_two.py", "9_nine.py"]

    async def test_other_entries_and_underscored_files_are_ignored(
        self, folder: Path, context: MigrationContext
    ) -> None:
        _put(
            folder,
            "_hidden.py",
            "raise RuntimeError('must not be imported')\n",
        )
        _put(
            folder,
            "__init__.py",
            "raise RuntimeError('must not be imported')\n",
        )
        _put(folder, "notes.txt", "text")
        _put(folder, "data.json", "{}")
        (folder / "__pycache__").mkdir()
        (folder / "package.py").mkdir()
        _put(folder, "real.py")
        root = await MigrationNode.build(folder, context)
        assert _chain(root) == ["root", "real.py"]

    async def test_links_go_both_ways(
        self, folder: Path, context: MigrationContext
    ) -> None:
        for name in ("a.py", "b.py", "c.py"):
            _put(folder, name)
        root = await MigrationNode.build(folder, context)
        first = root.next_migration
        assert first is not None
        second = first.next_migration
        assert second is not None
        third = second.next_migration
        assert third is not None
        assert first.prev_migration is root
        assert second.prev_migration is first
        assert third.prev_migration is second
        assert third.next_migration is None

    async def test_classes_are_taken_by_name(
        self, folder: Path, context: MigrationContext
    ) -> None:
        _put(folder, "a.py", BOTH)
        _put(folder, "b.py", FORWARD_ONLY)
        _put(folder, "c.py", "class Other:\n    pass\n")
        root = await MigrationNode.build(folder, context)
        first = root.next_migration
        assert first is not None
        second = first.next_migration
        assert second is not None
        third = second.next_migration
        assert third is not None
        assert first.forward_class is not None
        assert first.backward_class is not None
        assert first.forward_class.__name__ == "Forward"
        assert first.backward_class.__name__ == "Backward"
        assert second.forward_class is not None
        assert second.forward_class.__name__ == "Forward"
        assert second.backward_class is None
        assert third.forward_class is None
        assert third.backward_class is None

    async def test_a_subclass_gets_nodes_of_the_subclass(
        self, folder: Path, context: MigrationContext
    ) -> None:
        class TrackingMigrationNode(MigrationNode):
            pass

        _put(folder, "20240101000000_a.py", FORWARD_ONLY)
        _put(folder, "20240101000001_b.py", FORWARD_ONLY)
        root = await TrackingMigrationNode.build(folder, context)
        assert type(root) is TrackingMigrationNode
        node = root.next_migration
        assert node is not None
        while node is not None:
            assert type(node) is TrackingMigrationNode
            node = node.next_migration


class TestModules:
    async def test_file_runs_once_as_its_own_module_with_metadata(
        self, folder: Path, context: MigrationContext
    ) -> None:
        migration_file = _put(
            folder,
            "20240101_init.py",
            "import sys\n"
            "SEEN = (__name__, __file__,\n"
            "        __spec__.name if __spec__ else None,\n"
            "        __loader__ is not None,\n"
            "        sys.modules.get(__name__) is not None)\n"
            "class Forward:\n    pass\n",
        )
        root = await MigrationNode.build(folder, context)
        first = root.next_migration
        assert first is not None
        assert first.forward_class is not None
        name = first.forward_class.__module__
        module = sys.modules[name]
        assert name.endswith("_20240101_init")
        assert (
            name,
            str(migration_file.absolute()),
            name,
            True,
            True,
        ) == module.SEEN

    async def test_string_annotations_resolve_by_module_name(
        self, folder: Path, context: MigrationContext
    ) -> None:
        _put(
            folder,
            "20240102_ann.py",
            "from __future__ import annotations\n"
            "from typing import get_type_hints\n"
            "class Holder:\n    count: int = 1\n"
            "HINTS = get_type_hints(Holder, "
            "globalns=__import__('sys').modules[__name__].__dict__)\n"
            "class Forward:\n    pass\n",
        )
        root = await MigrationNode.build(folder, context)
        first = root.next_migration
        assert first is not None
        assert first.forward_class is not None
        module = sys.modules[first.forward_class.__module__]
        assert {"count": int} == module.HINTS

    async def test_syntax_error_names_the_file(
        self, folder: Path, context: MigrationContext
    ) -> None:
        _put(folder, "20240103_bad.py", BROKEN_SYNTAX)
        with pytest.raises(MigrationError) as raised:
            await MigrationNode.build(folder, context)
        assert "20240103_bad.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Fix the error that the text names in the migration file."
        )
        assert isinstance(raised.value.__cause__, SyntaxError)
        assert await _log_names(context) == []

    async def test_error_while_running_names_file_and_reason(
        self, folder: Path, context: MigrationContext
    ) -> None:
        _put(folder, "20240104_boom.py", BROKEN_RUN)
        with pytest.raises(MigrationError) as raised:
            await MigrationNode.build(folder, context)
        assert "20240104_boom.py" in str(raised.value)
        assert "no such thing here" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Fix the error that the text names in the migration file."
        )
        assert isinstance(raised.value.__cause__, ImportError)

    def test_a_file_without_a_loader_names_the_file(
        self, folder: Path
    ) -> None:
        odd_file = _put(folder, "20240105_odd.txt", BOTH)
        with pytest.raises(MigrationError) as raised:
            _classes_of(odd_file)
        assert "20240105_odd.txt" in str(raised.value)
        assert "no loader" in str(raised.value)
        assert raised.value.beanie_hint is not None
        assert "*.py" in raised.value.beanie_hint

    async def test_the_error_is_not_an_import_or_syntax_error(
        self, folder: Path, context: MigrationContext
    ) -> None:
        _put(folder, "x.py", BROKEN_RUN)
        with pytest.raises(MigrationError) as raised:
            await MigrationNode.build(folder, context)
        assert not isinstance(raised.value, (ImportError, SyntaxError))

    def test_importing_migrate_module_does_not_reconfigure_root_logger(
        self,
    ) -> None:
        root_logger = logging.getLogger()
        handlers_before = list(root_logger.handlers)
        level_before = root_logger.level

        assert migrate_module.__file__ is not None
        spec = importlib.util.spec_from_file_location(
            "beanie_executors_migrate_copy", migrate_module.__file__
        )
        assert spec is not None
        assert spec.loader is not None
        copy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(copy)
        assert copy is not migrate_module
        assert (
            copy.MigrationSettingsError
            is migrate_module.MigrationSettingsError
        )

        assert root_logger.handlers == handlers_before
        assert root_logger.level == level_before


class TestLog:
    def _three(self, folder: Path) -> None:
        for name in ("a.py", "b.py", "c.py"):
            _put(folder, name)

    async def test_no_current_entry_gives_the_start(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._three(folder)
        root = await MigrationNode.build(folder, context)
        assert root.name == "root"

    async def test_old_entries_that_are_not_current_do_not_count(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._three(folder)
        await _seed_log(context, "b.py", is_current=False)
        assert (await MigrationNode.build(folder, context)).name == "root"

    async def test_current_entry_gives_that_node(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._three(folder)
        await _seed_log(context, "b.py")
        node = await MigrationNode.build(folder, context)
        assert node.name == "b.py"
        assert node.next_migration is not None
        assert node.prev_migration is not None
        assert node.next_migration.name == "c.py"
        assert node.prev_migration.name == "a.py"

    async def test_current_root_gives_the_start(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._three(folder)
        await _seed_log(context, "root")
        node = await MigrationNode.build(folder, context)
        assert node.name == "root"
        assert node.next_migration is not None
        assert node.next_migration.name == "a.py"

    async def test_the_newest_current_entry_counts(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._three(folder)
        await _seed_log(context, "a.py", ts=datetime(2025, 1, 2, tzinfo=UTC))
        await _seed_log(context, "c.py", ts=datetime(2025, 1, 1, tzinfo=UTC))
        assert (await MigrationNode.build(folder, context)).name == "c.py"

    async def test_unknown_current_entry_is_refused(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._three(folder)
        await _seed_log(context, "gone.py")
        with pytest.raises(MigrationError) as raised:
            await MigrationNode.build(folder, context)
        assert "gone.py" in str(raised.value)
        assert str(folder) in str(raised.value)
        assert raised.value.beanie_hint == (
            "Put the file back under that name, or fix the migration log."
        )
        assert await _log_names(context) == [("gone.py", True)]

    async def test_empty_folder_with_a_current_file_is_refused(
        self, folder: Path, context: MigrationContext
    ) -> None:
        await _seed_log(context, "a.py")
        with pytest.raises(MigrationError) as raised:
            await MigrationNode.build(folder, context)
        assert "a.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Put the file back under that name, or fix the migration log."
        )

    async def test_files_are_loaded_before_the_log_error(
        self, folder: Path, context: MigrationContext
    ) -> None:
        _put(folder, "a.py", BROKEN_RUN)
        await _seed_log(context, "gone.py")
        with pytest.raises(MigrationError) as raised:
            await MigrationNode.build(folder, context)
        assert "a.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Fix the error that the text names in the migration file."
        )

    async def test_the_log_needs_no_earlier_setup(
        self, folder: Path, context: MigrationContext
    ) -> None:
        await context.database["migrations_log"].drop()
        _put(folder, "a.py")
        root = await MigrationNode.build(folder, context)
        assert root.name == "root"


class TestSkipping:
    def _chain_files(self, folder: Path) -> None:
        _put(folder, "a.py")
        _put(folder, "b.py", BROKEN_SYNTAX)
        _put(folder, "c.py")

    async def test_a_skipped_file_is_not_loaded(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._chain_files(folder)
        root = await MigrationNode.build(folder, context, skip_files={"b.py"})
        assert root.next_migration is not None
        second = root.next_migration.next_migration
        assert second is not None
        assert second.name == "b.py"
        assert second.forward_class is None
        assert second.backward_class is None
        assert _chain(root) == ["root", "a.py", "b.py", "c.py"]
        assert await _log_names(context) == []

    async def test_a_broken_file_without_skip_is_an_error(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._chain_files(folder)
        with pytest.raises(MigrationError) as raised:
            await MigrationNode.build(folder, context)
        assert "b.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Fix the error that the text names in the migration file."
        )

    async def test_unknown_name_is_refused(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._chain_files(folder)
        with pytest.raises(MigrationError) as raised:
            await MigrationNode.build(
                folder, context, skip_files={"nothing.py"}
            )
        assert "nothing.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Check the names given with --ignore-file against the files of the folder."
        )

    async def test_a_name_without_the_suffix_is_refused(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._chain_files(folder)
        with pytest.raises(MigrationError) as raised:
            await MigrationNode.build(folder, context, skip_files={"b"})
        assert "name b in " in str(raised.value)
        assert raised.value.beanie_hint == (
            "Check the names given with --ignore-file against the files of the folder."
        )

    async def test_forward_needing_a_skipped_file_is_refused(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._chain_files(folder)
        await _seed_log(context, "a.py")
        node = await MigrationNode.build(folder, context, skip_files={"b.py"})
        with pytest.raises(MigrationError) as raised:
            await _run(node, _forward())
        assert "b.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Run it again without --ignore-file for it, or choose another migration."
        )
        assert await _log_names(context) == [("a.py", True)]

    async def test_forward_stopping_before_the_skipped_file_works(
        self, folder: Path, context: MigrationContext
    ) -> None:
        for name in ("a.py", "b.py", "c.py"):
            _put(folder, name)
        await _seed_log(context, "a.py")
        node = await MigrationNode.build(folder, context, skip_files={"c.py"})
        await _run(node, _forward(distance=1))
        assert (await _log_names(context))[-1] == ("b.py", True)
        with pytest.raises(MigrationError) as raised:
            await _run(node, _forward(distance=2))
        assert "c.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Run it again without --ignore-file for it, or choose another migration."
        )

    async def test_a_skipped_file_already_applied_is_not_needed(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._chain_files(folder)
        await _seed_log(context, "a.py", "b.py", is_current=False)
        await _seed_log(context, "c.py")
        node = await MigrationNode.build(
            folder, context, skip_files={"a.py", "b.py"}
        )
        assert node.name == "c.py"
        await _run(node, _forward())
        assert await _log_names(context) == [
            ("a.py", False),
            ("b.py", False),
            ("c.py", True),
        ]

    async def test_backward_over_a_skipped_file_is_refused(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._chain_files(folder)
        await _seed_log(context, "a.py", "b.py", is_current=False)
        await _seed_log(context, "c.py")
        node = await MigrationNode.build(folder, context, skip_files={"b.py"})
        with pytest.raises(MigrationError) as raised:
            await _run(node, _backward(distance=2))
        assert "b.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Run it again without --ignore-file for it, or choose another migration."
        )
        assert await _log_names(context) == [
            ("a.py", False),
            ("b.py", False),
            ("c.py", True),
        ]

    async def test_backward_outside_the_skipped_range_works(
        self, folder: Path, context: MigrationContext
    ) -> None:
        for name in ("a.py", "b.py", "c.py"):
            _put(folder, name)
        await _seed_log(context, "a.py", "b.py", is_current=False)
        await _seed_log(context, "c.py")
        node = await MigrationNode.build(folder, context, skip_files={"a.py"})
        await _run(node, _backward(distance=1))
        assert await _log_names(context) == [
            ("a.py", False),
            ("b.py", False),
            ("c.py", False),
            ("b.py", True),
        ]

    async def test_a_skipped_current_file_is_returned(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._chain_files(folder)
        await _seed_log(context, "a.py", is_current=False)
        await _seed_log(context, "b.py")
        node = await MigrationNode.build(folder, context, skip_files={"b.py"})
        assert node.name == "b.py"
        with pytest.raises(MigrationError) as raised:
            await _run(node, _backward())
        assert "b.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Run it again without --ignore-file for it, or choose another migration."
        )
        await _run(node, _forward())
        assert await _log_names(context) == [
            ("a.py", False),
            ("b.py", False),
            ("c.py", True),
        ]

    async def test_several_files_each_follow_the_rules(
        self, folder: Path, context: MigrationContext
    ) -> None:
        self._chain_files(folder)
        _put(folder, "d.py")
        await _seed_log(context, "a.py")
        node = await MigrationNode.build(
            folder, context, skip_files={"b.py", "d.py"}
        )
        with pytest.raises(MigrationError) as raised:
            await _run(node, _forward())
        assert "b.py" in str(raised.value)
        assert raised.value.beanie_hint == (
            "Run it again without --ignore-file for it, or choose another migration."
        )
