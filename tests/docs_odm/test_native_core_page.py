"""docs/odm/native-core.md: the required version line and the texts of the
errors are the ones of the code (`beanie._odm.utils.core_loader`)."""

import re
import subprocess
import sys

import pytest

from beanie._odm.utils.core_loader import (
    CORE_REQUIRES,
    _pip_spec,
    check_core_version,
)
from beanie._optional import pip_command
from beanie.exceptions import MissingDependencyError
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

PAGE = (REPOSITORY / "docs" / "odm" / "native-core.md").read_text(
    encoding="utf-8"
)


def test_the_page_shows_the_text_of_a_wrong_version():
    with pytest.raises(MissingDependencyError) as caught:
        check_core_version("0.5.0")
    assert f"MissingDependencyError: {caught.value}" in PAGE


def test_the_page_shows_the_text_of_a_missing_core():
    code = (
        "import sys\n"
        "from beanie._odm.utils.core_loader import load_core\n"
        "sys.modules['beanie_core'] = None\n"
        "try:\n    load_core()\nexcept ImportError as error:\n"
        "    print(error)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    assert f"MissingDependencyError: {done.stdout.strip()}" in PAGE


def test_the_page_shows_the_text_of_a_core_without_a_version():
    code = (
        "import sys, types\n"
        "from beanie._odm.utils.core_loader import load_core\n"
        "sys.modules['beanie_core'] = types.ModuleType('beanie_core')\n"
        "try:\n    load_core()\nexcept ImportError as error:\n"
        "    print(error)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    assert f"MissingDependencyError: {done.stdout.strip()}" in PAGE


def test_the_page_names_the_release_line_the_code_needs():
    spec = _pip_spec(CORE_REQUIRES)
    assert pip_command(f"beanie-core{spec}") in PAGE
    major, minor, patch = CORE_REQUIRES
    assert f"the exact minor ({major}.{minor}.x)" in PAGE
    assert f"at least the patch it names ({major}.{minor}.{patch})" in PAGE
    assert re.search(
        rf"^version = \"{major}\.{minor}\.{patch}\"$",
        (REPOSITORY / "rust" / "Cargo.toml").read_text(encoding="utf-8"),
        re.M,
    )


def test_the_bson_encoders_row_lists_the_rules_of_the_code():
    page = (REPOSITORY / "docs" / "odm" / "defining-a-document.md").read_text(
        encoding="utf-8"
    )
    row = next(
        line
        for line in page.splitlines()
        if line.startswith("| `bson_encoders`")
    )
    for rule in (
        "subclass",
        "replaces the built-in rule",
        "not to dict keys",
        "not encoded again",
        "queries and updates",
    ):
        assert rule in row
