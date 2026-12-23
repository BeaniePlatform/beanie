"""A set is written in the same order in every process, whatever the hash seed
of that process is: the order comes from the values, not from the hash. The
programs run in real child Python processes."""

import subprocess

import pytest

import beanie
from tests.support.process import REPOSITORY, run_python

pytestmark = pytest.mark.contract

SEEDS = ("0", "1", "2")


def run_with_seed(program: str, seed: str) -> subprocess.CompletedProcess[str]:
    """Run `program` in a fresh interpreter with the given hash seed, with the
    checkout under test first on the import path."""
    done = run_python(
        program,
        cwd=REPOSITORY,
        env={"PYTHONHASHSEED": seed},
        isolated=False,
    )
    assert done.returncode == 0, done.stderr  # the import error stays visible
    return done


def test_the_child_process_imports_the_beanie_of_this_test_run():
    done = run_with_seed("import beanie; print(beanie.__file__)", "0")

    assert done.stdout.strip() == beanie.__file__


def test_a_failing_child_process_shows_its_error_text():
    with pytest.raises(AssertionError) as caught:
        run_with_seed("import a_module_that_does_not_exist", "0")

    assert "ModuleNotFoundError" in str(caught.value)


def test_the_child_processes_do_see_the_order_of_the_hash_seed():
    # the proof that the test below can fail: an unsorted set prints in
    # another order under another seed
    program = 'print(list({f"text-{n}" for n in range(20)}))'

    answers = {run_with_seed(program, seed).stdout for seed in SEEDS}

    assert len(answers) > 1


def test_the_order_is_the_same_in_processes_with_other_hash_seeds():
    program = (
        "from beanie._odm.utils.encoder import Encoder\n"
        'words = {f"text-{n}" for n in range(20)}\n'
        "print(Encoder().encode(words))\n"
    )

    answers = {run_with_seed(program, seed).stdout for seed in SEEDS}

    assert len(answers) == 1


def test_a_set_of_dataclasses_has_the_same_order_in_processes_with_other_hash_seeds():
    program = (
        "import dataclasses\n"
        "from beanie._odm.utils.encoder import Encoder\n"
        "@dataclasses.dataclass(frozen=True)\n"
        "class Tag:\n"
        "    label: str\n"
        'tags = {Tag(f"text-{n}") for n in range(20)}\n'
        "print(Encoder().encode(tags))\n"
    )

    answers = {run_with_seed(program, seed).stdout for seed in SEEDS}

    assert len(answers) == 1
    assert "'label': 'text-0'" in answers.pop()
