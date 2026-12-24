"""tests/support/process_state.py: the narrow reset of the database state of
the process: the active Database block is forgotten and so is the list of
databases a model was prepared for."""

import sys

import pytest

from beanie import Document
from beanie.database import Database
from beanie.exceptions import DatabaseMismatchError
from tests.support.database import init, scratch_database
from tests.support.process import REPOSITORY
from tests.support.process_state import (
    forgotten_modules,
    load_script,
    loaded_script,
    reset_state,
    temporary_module,
)

pytestmark = pytest.mark.unit


class Note(Document):
    title: str


async def test_a_reset_forgets_the_open_block_and_the_prepared_databases():
    async with init(Note), scratch_database("other") as other:
        with Database(other):
            with pytest.raises(DatabaseMismatchError):
                await Note.find_one()
            reset_state()
            assert await Note.find_one() is None


def test_a_temporary_module_is_known_by_name_in_the_block_only():
    with temporary_module("example") as module:
        assert sys.modules[module.__name__] is module
        assert module.__name__.startswith("example_")
    assert module.__name__ not in sys.modules


def test_a_temporary_module_is_removed_after_an_error():
    with pytest.raises(KeyError), temporary_module("example") as module:
        raise KeyError("boom")
    assert module.__name__ not in sys.modules


def test_forgotten_modules_removes_what_the_block_imported(tmp_path):
    (tmp_path / "forgetme_pkg.py").write_text("VALUE = 1\n")
    sys.path.insert(0, str(tmp_path))
    try:
        with forgotten_modules("forgetme_pkg"):
            __import__("forgetme_pkg")
            assert "forgetme_pkg" in sys.modules
    finally:
        sys.path.remove(str(tmp_path))
    assert "forgetme_pkg" not in sys.modules


def test_a_script_is_loaded_under_its_name():
    with forgotten_modules("verify_version_probe"):
        module = load_script(
            "verify_version_probe",
            REPOSITORY / "scripts" / "verify_package_version.py",
        )
        assert sys.modules["verify_version_probe"] is module
        assert hasattr(module, "main")


FAILING_SCRIPT = "raise RuntimeError('the script fails')\n"


def test_a_script_that_fails_leaves_nothing_registered(tmp_path):
    script = tmp_path / "failing_probe.py"
    script.write_text(FAILING_SCRIPT)
    with pytest.raises(RuntimeError, match="the script fails"):
        load_script("failing_probe", script)
    assert "failing_probe" not in sys.modules


def test_a_script_that_fails_leaves_the_old_entry_in_place(tmp_path):
    script = tmp_path / "failing_probe.py"
    script.write_text(FAILING_SCRIPT)
    with temporary_module("taken") as taken:
        with pytest.raises(RuntimeError):
            load_script(taken.__name__, script)
        assert sys.modules[taken.__name__] is taken


def test_the_context_form_restores_what_was_there_before(tmp_path):
    script = tmp_path / "probe_script.py"
    script.write_text("VALUE = 7\n")
    with temporary_module("taken") as taken:
        with loaded_script(taken.__name__, script) as module:
            assert sys.modules[taken.__name__] is module
            assert module.VALUE == 7
        assert sys.modules[taken.__name__] is taken
    with loaded_script("probe_script", script) as module:
        assert "probe_script" in sys.modules
    assert "probe_script" not in sys.modules
