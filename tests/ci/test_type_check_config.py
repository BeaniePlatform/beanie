"""The tests of `tests/ci` are type checked (BEANI-1914, decision 101 A).

These files guard the CI (tables, workflows, coverage), so a type error in them
hides a real fault. mypy (the pre-commit hook) and pyright (`[tool.pyright]`)
both read them, and a job of the workflow runs both on every pull request."""

import re
import shlex
import tomllib
from typing import Any

import yaml

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
PYPROJECT = ROOT / "pyproject.toml"
PRE_COMMIT = ROOT / ".pre-commit-config.yaml"
WORKFLOW = ROOT / ".github" / "workflows" / "github-actions-tests.yml"
SOME_FILE = "tests/ci/test_type_check_config.py"


def pyright_include(config: dict[str, Any]) -> list[str]:
    return list(config["tool"]["pyright"]["include"])


def mypy_exclude(hooks: dict[str, Any]) -> str | None:
    for repo in hooks["repos"]:
        for hook in repo["hooks"]:
            if hook["id"] == "mypy":
                return hook.get("exclude")
    raise AssertionError("the pre-commit file has no mypy hook")


def type_check_commands(jobs: dict[str, Any]) -> list[str]:
    """The `run` lines of the steps of every job, that call mypy or pyright."""
    lines = []
    for job in jobs.values():
        for step in job.get("steps", []):
            for line in str(step.get("run", "")).splitlines():
                if re.search(r"(?:^|\s)(mypy|pyright)(?:\s|$)", line):
                    lines.append(line.strip())
    return lines


def test_pyright_reads_tests_ci():
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    assert "tests/ci" in pyright_include(config)


def test_the_mypy_hook_does_not_skip_tests_ci():
    hooks = yaml.safe_load(PRE_COMMIT.read_text(encoding="utf-8"))
    exclude = mypy_exclude(hooks)
    assert exclude is None or re.search(exclude, SOME_FILE) is None


def test_the_workflow_runs_mypy_and_pyright_over_tests_ci():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    commands = type_check_commands(jobs)
    assert "mypy beanie tests/ci" in commands, commands
    # no arguments: the include of pyproject.toml decides what is read
    assert "pyright" in commands, commands


def test_the_search_of_the_commands_finds_a_call_and_not_a_name():
    jobs = {
        "a": {"steps": [{"run": "pip install mypy-extensions\nmypy beanie"}]},
        "b": {"steps": [{"uses": "x/y@v1"}, {"run": "pyright"}]},
    }
    assert type_check_commands(jobs) == ["mypy beanie", "pyright"]


def test_the_checkers_are_installed_with_a_lower_bound():
    """A checker without a bound takes any version, also one with a known
    vulnerability (rule 114: each dependency has a bound that was looked up in
    OSV)."""
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    installs = []
    for step in jobs["type-check"]["steps"]:
        for line in str(step.get("run", "")).splitlines():
            if line.startswith("pip install"):
                installs.extend(shlex.split(line))
    for name in ("mypy", "types-click"):
        pattern = rf"{re.escape(name)}>=\d+(\.\d+)*"
        assert any(re.fullmatch(pattern, word) for word in installs), name
