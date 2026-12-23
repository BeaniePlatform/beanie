"""Coverage settings of pyproject.toml (BEANI-1845)."""

import tomllib
from typing import Any

from tests.support.process import REPOSITORY

ROOT = REPOSITORY


def coverage_config() -> dict[str, Any]:
    config = tomllib.loads(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    return config["tool"]["coverage"]


def test_pyproject_does_not_exclude_pragma_no_cover():
    excluded = coverage_config()["report"]["exclude_lines"]
    assert "pragma: no cover" not in excluded


def test_beanie_is_the_source_of_coverage():
    assert coverage_config()["run"]["source"] == ["beanie"]


def test_branches_are_measured():
    assert coverage_config()["run"]["branch"] is True


def test_paths_are_relative_so_the_data_of_all_jobs_combine():
    assert coverage_config()["run"]["relative_files"] is True


def test_there_is_no_single_number_for_the_whole_package():
    # the floors per package replace it (tests/ci/coverage_floors.json)
    assert "fail_under" not in coverage_config()["report"]
