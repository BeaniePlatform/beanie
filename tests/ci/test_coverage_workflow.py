"""The CI jobs send coverage data to the check (BEANI-1845, BEANI-1895).

The jobs are taken from the workflow file, not from a list in the test: a job
that runs pytest, in whatever way, and is not covered by the rules makes the
test fail. The rules are in `tests/ci/workflow_coverage.py`. Here they run on
the real workflow, and on a small reference workflow (built in this module)
with one fault each, to see that every fault is found.
"""

import copy
from collections.abc import Callable
from typing import Any

import pytest
import yaml

from tests.ci import workflow_coverage as rules
from tests.support.process import REPOSITORY

ROOT = REPOSITORY
WORKFLOW = ROOT / ".github" / "workflows" / "github-actions-tests.yml"
INDEX = "${{ strategy.job-index }}"

Jobs = dict[str, Any]


def test_the_real_workflow_follows_the_rules():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    assert rules.jobs_with_pytest(jobs), "the file has no job with pytest"
    assert rules.problems(jobs) == []


# ------------------------------------------------- a small reference workflow


def upload(name: str) -> dict[str, Any]:
    return {
        "uses": "actions/upload-artifact@v4",
        "if": "always()",
        "with": {
            "name": f"coverage-{name}",
            "path": ".coverage.*",
            "include-hidden-files": True,
            "if-no-files-found": "error",
        },
    }


def reference() -> Jobs:
    """A workflow that follows the rules: a matrix job with one pytest run, a
    job with two runs, a job without pytest, and the job that combines."""
    return {
        "alpha": {
            "strategy": {"matrix": {"python": ["3.12", "3.13"]}},
            "env": {"COVERAGE_FILE": f".coverage.alpha-{INDEX}"},
            "steps": [
                {"run": "pip install -U pytest pytest-cov"},
                {"run": "pytest -v --cov=beanie tests/a"},
                upload(f"alpha-{INDEX}"),
            ],
        },
        "beta": {
            "env": {"COVERAGE_FILE": ".coverage.beta"},
            "steps": [
                {
                    "run": "set -o pipefail\n"
                    "pytest -v --cov=beanie --cov-append tests/b | tee b.txt\n"
                    "pytest -v --cov=beanie --cov-append tests/c"
                },
                upload("beta"),
            ],
        },
        "build": {"steps": [{"run": "python -m build"}]},
        "coverage-check": {
            "needs": ["alpha", "beta"],
            "steps": [
                {
                    "uses": "actions/download-artifact@v4",
                    "with": {
                        "pattern": "coverage-*",
                        "merge-multiple": True,
                        "path": "coverage-data",
                    },
                },
                {
                    "run": "coverage combine coverage-data\n"
                    "coverage json -o coverage.json"
                },
                {"run": "python -m tests.ci.coverage_check coverage.json"},
            ],
        },
    }


def test_the_reference_workflow_follows_the_rules():
    assert rules.problems(reference()) == []
    assert rules.jobs_with_pytest(reference()) == ["alpha", "beta"]


def test_an_install_of_pytest_is_not_a_run_of_pytest():
    jobs = reference()
    jobs["setup"] = {
        "steps": [
            {"run": "pip install pytest"},
            {"run": "uv pip install -U pytest pytest-xdist"},
        ]
    }
    assert "setup" not in rules.jobs_with_pytest(jobs)
    assert rules.problems(jobs) == []


def good_job(name: str, command: str) -> dict[str, Any]:
    return {
        "env": {"COVERAGE_FILE": f".coverage.{name}"},
        "steps": [{"run": command}, upload(name)],
    }


def test_a_flag_that_only_starts_like_no_cov_is_not_the_flag():
    jobs = reference()
    jobs["gamma"] = good_job(
        "gamma", "pytest -v --cov=beanie --cov-append --no-cov-on-fail tests/g"
    )
    jobs["coverage-check"]["needs"].append("gamma")
    assert rules.problems(jobs) == []


GOOD_WITH_QUOTES = [
    "pytest -m 'not slow' --cov=beanie tests/x",
    'pytest -k "a or b" --cov=beanie tests/x',
    'pytest -v -m "not slow" --cov=beanie --cov-append tests/x',
    'pytest -k "(a or b)" --cov=beanie tests/x',
    'pytest -k "a && b" --cov=beanie tests/x',
    'bash -c "pytest --cov=beanie tests/x"',
]


@pytest.mark.parametrize("command", GOOD_WITH_QUOTES)
def test_a_right_command_with_quotes_is_no_fault(command):
    jobs = reference()
    jobs["delta"] = good_job("delta", command)
    jobs["coverage-check"]["needs"].append("delta")
    assert rules.problems(jobs) == []


def test_needs_may_be_one_name_as_a_string():
    jobs = reference()
    del jobs["beta"]
    jobs["coverage-check"]["needs"] = "alpha"
    assert rules.problems(jobs) == []


def test_needs_as_a_string_still_finds_a_job_that_is_forgotten():
    jobs = reference()
    jobs["coverage-check"]["needs"] = "alpha"
    found = rules.problems(jobs)
    assert found == ["coverage-check does not wait for beta (needs)"]


# --------------------------------------------------------------- the faults


def ninth(command: str, **more: Any) -> Callable[[Jobs], None]:
    """Add a job that is not in the workflow, with one step."""

    def add(jobs: Jobs) -> None:
        jobs["ninth"] = {"steps": [{"run": command}], **more}

    return add


def ninth_with_upload_outside_needs(jobs: Jobs) -> None:
    job = copy.deepcopy(jobs["beta"])
    job["env"]["COVERAGE_FILE"] = ".coverage.ninth"
    job["steps"][-1] = upload("ninth")
    jobs["ninth"] = job


def drop_hidden_files(jobs: Jobs) -> None:
    del jobs["alpha"]["steps"][-1]["with"]["include-hidden-files"]


def drop_if_no_files(jobs: Jobs) -> None:
    del jobs["alpha"]["steps"][-1]["with"]["if-no-files-found"]


def wrong_upload_path(jobs: Jobs) -> None:
    jobs["beta"]["steps"][-1]["with"]["path"] = ".coverage"


def drop_append(jobs: Jobs) -> None:
    run = jobs["beta"]["steps"][0]["run"]
    jobs["beta"]["steps"][0]["run"] = run.replace(" --cov-append", "")


def wrong_data_file(jobs: Jobs) -> None:
    jobs["beta"]["env"]["COVERAGE_FILE"] = ".coverage.other"


def matrix_job_without_index(jobs: Jobs) -> None:
    jobs["alpha"]["env"]["COVERAGE_FILE"] = ".coverage.alpha"


def turn_coverage_off(jobs: Jobs) -> None:
    run = jobs["beta"]["steps"][0]["run"]
    jobs["beta"]["steps"][0]["run"] = run.replace(
        "--cov=beanie --cov-append", "--no-cov"
    )


def forget_a_job_in_needs(jobs: Jobs) -> None:
    jobs["coverage-check"]["needs"].remove("beta")


def need_a_job_without_tests(jobs: Jobs) -> None:
    jobs["coverage-check"]["needs"].append("build")


def drop_the_download(jobs: Jobs) -> None:
    del jobs["coverage-check"]["steps"][0]


def drop_the_combine_step(jobs: Jobs) -> None:
    steps = jobs["coverage-check"]["steps"]
    steps[:] = [s for s in steps if "combine" not in s.get("run", "")]


def drop_the_check_step(jobs: Jobs) -> None:
    steps = jobs["coverage-check"]["steps"]
    steps[:] = [s for s in steps if "coverage_check" not in s.get("run", "")]


def drop_the_check_job(jobs: Jobs) -> None:
    del jobs["coverage-check"]


def no_pytest_anywhere(jobs: Jobs) -> None:
    for name in ("alpha", "beta"):
        jobs[name]["steps"] = [{"run": "echo nothing"}]


# the ways to start pytest that a line starting with "pytest" misses
FORMS = [
    "python -m pytest --no-cov tests/x",
    "uv run pytest --no-cov tests/x",
    "cd tests && pytest --no-cov x",
    "coverage run -m pytest tests/x",
    "pytest --cov=other_pkg tests/x",
    "pytest tests/x",
    "if true; then pytest --no-cov x; fi",
    "pip install . && pytest --no-cov tests/x",
    "pytest --no-cov -k install tests/x",
    'bash -c "pytest --no-cov tests/x"',
    "(pytest --no-cov tests/x)",
    "pytest -m 'not slow' --no-cov tests/x",
    'pytest -v -m "not slow" --no-cov tests/x',
    "pytest -k '(a or b)' --no-cov tests/x",
]

FAULTS: list[tuple[str, Callable[[Jobs], None], str]] = [
    ("ninth, no-cov", ninth("pytest -v --no-cov tests/x"), "ninth"),
    (
        "ninth, cov and no upload",
        ninth(
            "pytest -v --cov=beanie tests/x",
            env={"COVERAGE_FILE": ".coverage.ninth"},
        ),
        "upload",
    ),
    ("ninth, outside needs", ninth_with_upload_outside_needs, "needs"),
    *[(f"form: {form}", ninth(form), "ninth") for form in FORMS],
    ("no include-hidden-files", drop_hidden_files, "include-hidden-files"),
    ("no if-no-files-found", drop_if_no_files, "if-no-files-found"),
    ("wrong upload path", wrong_upload_path, "path"),
    ("no cov-append", drop_append, "--cov-append"),
    ("wrong data file", wrong_data_file, "COVERAGE_FILE"),
    ("matrix job without index", matrix_job_without_index, "COVERAGE_FILE"),
    ("coverage off in a job", turn_coverage_off, "beta"),
    ("job forgotten in needs", forget_a_job_in_needs, "beta"),
    ("needs a job without tests", need_a_job_without_tests, "build"),
    ("no download", drop_the_download, "download-artifact"),
    ("no combine step", drop_the_combine_step, "coverage combine"),
    ("no check step", drop_the_check_step, "coverage_check"),
    ("no check job", drop_the_check_job, "coverage-check"),
    ("no pytest anywhere", no_pytest_anywhere, "no job"),
]


@pytest.mark.parametrize(
    "mutate, word",
    [(fault[1], fault[2]) for fault in FAULTS],
    ids=[fault[0] for fault in FAULTS],
)
def test_every_fault_is_found(mutate, word):
    jobs = reference()
    mutate(jobs)
    found = rules.problems(jobs)
    assert found, "the fault was not found"
    assert any(word in line for line in found), found
