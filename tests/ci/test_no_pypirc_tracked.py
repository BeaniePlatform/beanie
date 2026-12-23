"""`.pypirc` holds package-index credentials and must never be tracked in git
and must stay listed in `.gitignore`."""

import subprocess

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit


def test_pypirc_is_not_tracked_in_git() -> None:
    result = subprocess.run(
        ["git", "-C", str(REPOSITORY), "ls-files", ".pypirc"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == ""


def test_pypirc_is_ignored_by_gitignore() -> None:
    result = subprocess.run(
        ["git", "-C", str(REPOSITORY), "check-ignore", ".pypirc"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == ".pypirc"
