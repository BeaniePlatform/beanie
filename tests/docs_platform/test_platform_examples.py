"""The examples of the rules of contracts/platform.md, run for real (#944).

Each test says which rule it runs (PLAT-...). The contract names the test in
its line "Пример запущен". Every test that needs a database works in its own
database `beanie_plat_...`, dropped at the end. The test server is a single
node, so a migration runs with `use_transaction=False`.
"""

import re
import sys
import tomllib
from datetime import datetime

import pytest
from click.testing import CliRunner

from beanie.exceptions import MigrationError
from beanie.executors.cli import cli
from beanie.executors.migrate import MigrationSettings, run_migrate
from beanie.migrations._models import RunningDirections
from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY, run_python

REPO = REPOSITORY

SOFT_DELETE_FILE = """
from datetime import datetime

from beanie import Document
from beanie.migrations import iterative_migration


class OldItem(Document):
    name: str
    deleted_at: datetime | None = None

    class Settings:
        name = "items"
        use_soft_delete = True


class Item(Document):
    title: str
    deleted_at: datetime | None = None

    class Settings:
        name = "items"
        use_soft_delete = True


class Forward:
    @iterative_migration()
    async def name_to_title(
        self, input_document: OldItem, output_document: Item
    ):
        output_document.title = input_document.name


class Backward:
    @iterative_migration()
    async def title_to_name(
        self, input_document: Item, output_document: OldItem
    ):
        output_document.name = input_document.title
"""

REVISION_FILE = """
from uuid import UUID

from beanie import Document
from beanie.migrations import iterative_migration


class OldPart(Document):
    name: str
    revision_id: UUID | None = None

    class Settings:
        name = "parts"
        use_revision = True


class Part(Document):
    title: str
    revision_id: UUID | None = None

    class Settings:
        name = "parts"
        use_revision = True


class Forward:
    @iterative_migration()
    async def name_to_title(
        self, input_document: OldPart, output_document: Part
    ):
        output_document.title = input_document.name


class Backward:
    @iterative_migration()
    async def title_to_name(
        self, input_document: Part, output_document: OldPart
    ):
        output_document.name = input_document.title
"""

RENAME_FILE = """
from beanie import Document
from beanie.migrations import free_fall_migration


class Note(Document):
    title: str = ""

    class Settings:
        name = "notes"


class Forward:
    @free_fall_migration(document_models=[Note])
    async def {forward}(self, session):
        await Note.get_pymongo_collection().update_many(
            {{}}, {{"$set": {{"step": "{forward}"}}}}, session=session
        )


class Backward:
    @free_fall_migration(document_models=[Note])
    async def {backward}(self, session):
        await Note.get_pymongo_collection().update_many(
            {{}}, {{"$unset": {{"step": ""}}}}, session=session
        )
"""

BROKEN_FILE = """
from beanie import Document
from beanie.migrations import free_fall_migration


class Note(Document):
    title: str = ""

    class Settings:
        name = "notes"


class Forward:
    @free_fall_migration(document_models=[Note])
    async def explode(self, session):
        raise RuntimeError("this migration fails")


class Backward:
    pass
"""


@pytest.fixture
async def space(cli, tmp_path):
    """A folder for the migration files and a database of its own."""
    name = unique_database_name("plat")
    yield tmp_path, cli[name]
    await cli.drop_database(name)


def settings_for(folder, database, **more) -> MigrationSettings:
    return MigrationSettings(
        connection_string=server_dsn(),
        database=database.name,
        out=str(folder),
        use_transaction=False,
        **more,
    )


async def current_log(database) -> list[str]:
    rows = (
        await database["migrations_log"].find({"is_current": True}).to_list()
    )
    return [row["name"] for row in rows]


# PLAT-MIG-07
async def test_soft_deleted_rows_are_migrated_and_stay_deleted(space):
    folder, database = space
    (folder / "20260101000000_items.py").write_text(SOFT_DELETE_FILE)
    await database["items"].insert_many(
        [
            {"name": "live"},
            {"name": "gone", "_deleted_at": datetime(2026, 1, 1)},
        ]
    )
    await run_migrate(settings_for(folder, database))
    rows = {
        row["title"]: row for row in await database["items"].find({}).to_list()
    }
    assert set(rows) == {"live", "gone"}
    assert rows["gone"]["_deleted_at"] is not None
    assert rows["live"].get("_deleted_at") is None


# PLAT-MIG-07
async def test_a_class_with_a_revision_gets_a_new_revision_id(space):
    folder, database = space
    (folder / "20260101000000_parts.py").write_text(REVISION_FILE)
    await database["parts"].insert_many([{"name": "a"}, {"name": "b"}])
    await run_migrate(settings_for(folder, database))
    rows = await database["parts"].find({}).to_list()
    assert sorted(row["title"] for row in rows) == ["a", "b"]
    ids = {str(row["_revision_id"]) for row in rows}
    assert len(ids) == 2
    assert all(row["_revision_id"] is not None for row in rows)


# PLAT-MIG-10
async def test_the_log_keeps_one_current_name_and_follows_the_direction(space):
    folder, database = space
    (folder / "20260101000000_first.py").write_text(
        RENAME_FILE.format(forward="first", backward="first_back")
    )
    (folder / "20260102000000_second.py").write_text(
        RENAME_FILE.format(forward="second", backward="second_back")
    )
    await database["notes"].insert_many([{"title": "a"}])

    await run_migrate(settings_for(folder, database))
    assert await current_log(database) == ["20260102000000_second.py"]

    await run_migrate(
        settings_for(
            folder,
            database,
            direction=RunningDirections.BACKWARD,
            distance=1,
        )
    )
    assert await current_log(database) == ["20260101000000_first.py"]


# PLAT-MIG-10
async def test_a_failing_migration_writes_no_log(space):
    folder, database = space
    (folder / "20260101000000_explode.py").write_text(BROKEN_FILE)
    await database["notes"].insert_many([{"title": "a"}])
    with pytest.raises(RuntimeError, match="this migration fails"):
        await run_migrate(settings_for(folder, database))
    assert await database["migrations_log"].count_documents({}) == 0


# PLAT-MIG-11
async def test_a_file_that_the_log_names_must_exist(space):
    folder, database = space
    first = folder / "20260101000000_first.py"
    first.write_text(
        RENAME_FILE.format(forward="first", backward="first_back")
    )
    await database["notes"].insert_many([{"title": "a"}])
    await run_migrate(settings_for(folder, database))
    first.rename(folder / "20260101000000_renamed.py")

    with pytest.raises(
        MigrationError, match=re.escape("20260101000000_first.py")
    ):
        await run_migrate(settings_for(folder, database))
    assert await current_log(database) == ["20260101000000_first.py"]
    assert await database["notes"].count_documents({"step": "first"}) == 1


# PLAT-MIG-11
async def test_an_empty_folder_with_a_full_log_is_the_same_error(
    space, tmp_path_factory
):
    folder, database = space
    (folder / "20260101000000_first.py").write_text(
        RENAME_FILE.format(forward="first", backward="first_back")
    )
    await database["notes"].insert_many([{"title": "a"}])
    await run_migrate(settings_for(folder, database))
    empty = tmp_path_factory.mktemp("empty")
    with pytest.raises(
        MigrationError, match=re.escape("20260101000000_first.py")
    ):
        await run_migrate(settings_for(empty, database))


# PLAT-MIG-15
async def test_a_file_with_an_underscore_is_skipped(space):
    folder, database = space
    (folder / "_helper.py").write_text(BROKEN_FILE)
    (folder / "20260101000000_first.py").write_text(
        RENAME_FILE.format(forward="first", backward="first_back")
    )
    await database["notes"].insert_many([{"title": "a"}])
    await run_migrate(settings_for(folder, database))
    assert await current_log(database) == ["20260101000000_first.py"]


# PLAT-MIG-15
async def test_a_file_called_like_a_real_module_does_not_replace_it(space):
    folder, database = space
    (folder / "json.py").write_text(
        RENAME_FILE.format(forward="first", backward="first_back")
    )
    import json

    await database["notes"].insert_many([{"title": "a"}])
    await run_migrate(settings_for(folder, database))
    assert sys.modules["json"] is json
    assert hasattr(json, "dumps")
    assert await current_log(database) == ["json.py"]


# PLAT-MIG-15
async def test_a_failed_load_leaves_no_module_behind(space):
    folder, database = space
    (folder / "20260101000000_bad.py").write_text("raise ValueError('boom')")
    before = {name for name in sys.modules if "_beanie_migration_" in name}
    with pytest.raises(MigrationError, match="ValueError: boom"):
        await run_migrate(settings_for(folder, database))
    after = {name for name in sys.modules if "_beanie_migration_" in name}
    assert after == before


# PLAT-MIG-15
async def test_the_same_file_name_in_two_folders_is_two_modules(
    space, tmp_path_factory
):
    folder, database = space
    other = tmp_path_factory.mktemp("other")
    for place in (folder, other):
        (place / "20260101000000_first.py").write_text(
            RENAME_FILE.format(forward="first", backward="first_back")
        )
    await database["notes"].insert_many([{"title": "a"}])
    before = {name for name in sys.modules if "_beanie_migration_" in name}
    await run_migrate(settings_for(folder, database))
    await run_migrate(settings_for(other, database))
    after = {name for name in sys.modules if "_beanie_migration_" in name}
    assert len(after - before) == 2


# PLAT-CLI-10
def test_the_old_verbs_add_and_remove_are_not_commands():
    runner = CliRunner()
    for old in ("add", "remove"):
        result = runner.invoke(cli, ["admin", "user", old, "root"])
        assert result.exit_code == 2
        assert "No such command" in result.output
        assert "renamed" not in result.output


# PLAT-CLI-11
def test_the_old_command_name_warns_and_names_the_new_one():
    result = CliRunner().invoke(cli, ["migrate"])
    assert "warning:" in result.output
    assert "beanie migrations run" in result.output
    assert "will be removed in a future release" in result.output


# PLAT-CLI-13
def test_old_option_names_are_refused_with_a_hint(tmp_path):
    runner = CliRunner()
    with pytest.warns(DeprecationWarning, match="-p is deprecated"):
        result = runner.invoke(
            cli, ["migrations", "new", "-n", "x", "-p", str(tmp_path)]
        )
    assert result.exit_code == 0, result.output
    result = runner.invoke(
        cli, ["generate", "models", "--module", "app.models"]
    )
    assert result.exit_code == 2
    assert "No such option '--module'" in result.output


# PLAT-CLI-13
def test_the_new_option_name_makes_the_file(tmp_path):
    result = CliRunner().invoke(
        cli, ["migrations", "new", "-n", "x", "--out", str(tmp_path)]
    )
    assert result.exit_code == 0
    assert len(list(tmp_path.glob("*_x.py"))) == 1


# PLAT-PKG-02
def test_the_floors_of_the_dependencies_are_the_decided_ones():
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = data["project"]["dependencies"]
    assert "pymongo>=4.18.3,<5.0.0" in dependencies
    assert any(item.startswith("pydantic>=2.7") for item in dependencies)
    assert data["project"]["requires-python"] == ">=3.11,<3.16"


# PLAT-LIC-01, PLAT-TEL-01
def test_the_code_has_no_license_check_and_no_telemetry_call():
    names = ("license_key", "check_license", "telemetry", "analytics")
    for path in (REPO / "beanie").rglob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        for name in names:
            assert f"def {name}" not in text, (path, name)
            assert f"import {name}" not in text, (path, name)


# PLAT-PKG-04
def test_import_without_the_native_package_says_what_to_install():
    code = "import sys; sys.modules['beanie_core'] = None; import beanie"
    result = run_python(code, cwd=REPO, isolated=False, timeout=120)
    assert result.returncode != 0
    assert "Beanie needs the native package beanie-core" in result.stderr
    assert "pip install 'beanie-core>=0." in result.stderr
