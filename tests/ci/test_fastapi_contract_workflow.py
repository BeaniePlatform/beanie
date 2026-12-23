"""CI runs the contract test of `__signature__` on the lowest and on the
latest FastAPI (BEANI-2144).

The lowest one is read from pyproject.toml, so a change of the floor that
leaves the matrix behind fails here.
"""

import re
import tomllib
from typing import Any

import yaml

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
WORKFLOW = ROOT / ".github" / "workflows" / "github-actions-tests.yml"
CONTRACT = "tests/fastapi/test_signature_contract.py"


def job() -> dict[str, Any]:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return jobs["fastapi-versions"]


def floor_of_fastapi() -> str:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    requirements = project["project"]["optional-dependencies"]["fastapi"]
    [found] = [
        found
        for found in (
            re.fullmatch(r"fastapi>=([0-9.]+)", r.replace(" ", ""))
            for r in requirements
        )
        if found
    ]
    assert found, requirements
    return found.group(1)


def test_the_contract_file_exists():
    assert (ROOT / CONTRACT).is_file()


def test_the_matrix_has_the_floor_of_pyproject_and_the_latest():
    versions = job()["strategy"]["matrix"]["fastapi-version"]
    assert floor_of_fastapi() in [v.removesuffix(".*") for v in versions], (
        "the lowest FastAPI of pyproject.toml is not in the matrix of "
        f"fastapi-versions: {versions}"
    )
    assert "latest" in versions


def test_the_job_runs_the_contract_test_with_pytest():
    runs = [step.get("run", "") for step in job()["steps"]]
    assert any("pytest" in r and CONTRACT in r for r in runs)
