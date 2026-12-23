"""The hooks of the output class of an iterative migration: each converted
document goes through the `ValidateOnSave` hooks and then the `Replace` hooks
(the before hooks of the whole batch before anything is written, the after
hooks when the batch is written); `run_actions=False` runs no hook."""

import pytest

from beanie.executors.migrate import MigrationSettings, run_migrate
from tests.support.database import server_dsn, unique_database_name

pytestmark = pytest.mark.feature

MIGRATION_FILE = """
from pathlib import Path

from beanie import Document
from beanie.actions import Replace, ValidateOnSave, after_event, before_event
from beanie.migrations import iterative_migration

LOG = Path({log!r})


def note(line):
    with LOG.open("a") as handle:
        handle.write(line + "\\n")


class OldNote(Document):
    name: str

    class Settings:
        name = "notes"


class Note(Document):
    title: str

    class Settings:
        name = "notes"

    @before_event(ValidateOnSave)
    def before_validate(self):
        note("before validate " + self.title)

    @after_event(ValidateOnSave)
    def after_validate(self):
        note("after validate " + self.title)

    @before_event(Replace)
    def before_replace(self):
        note("before replace " + self.title)

    @after_event(Replace)
    def after_replace(self):
        note("after replace " + self.title)


class Forward:
    @iterative_migration(batch_size=10, run_actions={run_actions})
    async def name_to_title(
        self, input_document: OldNote, output_document: Note
    ):
        output_document.title = input_document.name
"""


@pytest.fixture
async def migrated(cli, tmp_path):
    """Run the migration over two stored rows; give the lines the hooks
    wrote. The folder holds the file of the migration."""
    name = unique_database_name("mig")
    await cli[name]["notes"].insert_many([{"name": "a"}, {"name": "b"}])

    async def run(run_actions: bool) -> list[str]:
        log = tmp_path / "hooks.log"
        folder = tmp_path / ("on" if run_actions else "off")
        folder.mkdir()
        (folder / "20260101000000_name_to_title.py").write_text(
            MIGRATION_FILE.format(log=str(log), run_actions=run_actions)
        )
        await run_migrate(
            MigrationSettings(
                connection_string=server_dsn(),
                database=name,
                out=str(folder),
                use_transaction=False,
            )
        )
        return log.read_text().splitlines() if log.exists() else []

    yield run
    await cli.drop_database(name)


async def test_a_migration_runs_the_validate_hooks_then_the_replace_hooks(
    migrated,
):
    assert await migrated(True) == [
        "before validate a",
        "after validate a",
        "before validate b",
        "after validate b",
        "before replace a",
        "before replace b",
        "after replace a",
        "after replace b",
    ]


async def test_a_migration_with_run_actions_off_runs_no_hook(migrated):
    assert await migrated(False) == []
