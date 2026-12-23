"""Release plumbing of beanie-core (#209): the import time version check
between beanie and the wheel, and the version files that must agree."""

import re

import pytest

from beanie._odm.utils import core_loader
from tests.ci.optional_imports import raised
from tests.support.process import REPOSITORY

ROOT = REPOSITORY


@pytest.mark.parametrize(
    "version, required",
    [
        ("0.1.0", (0, 1, 0)),
        ("0.1.7", (0, 1, 0)),
        ("0.1.0rc1", (0, 1, 0)),
        ("0.1.5", (0, 1, 5)),
        ("0.1.9", (0, 1, 5)),
        ("1.2.0", (1, 2, 0)),
        ("1.9.3", (1, 2, 0)),
        ("1.2.5", (1, 2, 5)),
        ("1.3.0", (1, 2, 5)),
    ],
)
def test_a_compatible_version_passes(version, required):
    core_loader.check_core_version(version, required)


@pytest.mark.parametrize(
    "version, required",
    [
        ("0.0.9", (0, 1, 0)),
        ("0.2.0", (0, 1, 0)),  # before 1.0 every minor release may break
        ("1.0.0", (0, 1, 0)),
        ("1.1.9", (1, 2, 0)),
        ("2.0.0", (1, 2, 0)),
        ("garbage", (0, 1, 0)),
        ("0.1.4", (0, 1, 5)),  # the patch can shift the arguments too
        ("1.2.4", (1, 2, 5)),
    ],
)
def test_an_incompatible_version_raises_a_clear_error(version, required):
    with pytest.raises(ImportError) as caught:
        core_loader.check_core_version(version, required)
    message = str(caught.value)
    assert version in message
    assert ".".join(map(str, required)) in message
    assert "pip install" in message


# the library error is a subclass of ImportError; the child reports its name
IMPORT_ERRORS = {"ImportError", "MissingDependencyError"}

LOAD = """
import sys
from beanie._odm.utils import core_loader


class Wheel:
    def __init__(self, version=None):
        if version is not None:
            self.__version__ = version


{setup}
core_loader.load_core()
"""


def load_with(setup: str) -> dict[str, str] | None:
    """`core_loader.load_core()` in a child process after `setup` put a
    fake `beanie_core` in its sys.modules; the error it raised, or None."""
    return raised(set(), LOAD.format(setup=setup))


def test_a_missing_package_is_an_error_that_says_what_to_install():
    found = load_with('sys.modules["beanie_core"] = None')
    assert found is not None
    assert found["kind"] in IMPORT_ERRORS
    assert "pip install" in found["text"]
    assert "beanie-core" in found["text"]


def test_a_wheel_without_a_version_is_refused():
    found = load_with('sys.modules["beanie_core"] = Wheel()')
    assert found is not None
    assert found["kind"] in IMPORT_ERRORS
    assert "version" in found["text"]


def test_a_wheel_of_the_wrong_version_is_refused_not_ignored():
    found = load_with('sys.modules["beanie_core"] = Wheel("9.0.0")')
    assert found is not None
    assert found["kind"] in IMPORT_ERRORS
    assert "9.0.0" in found["text"]


def test_a_wheel_of_the_previous_patch_is_refused_with_the_install_hint():
    major, minor, patch = (
        int(part) for part in _version("rust/Cargo.toml").split(".")
    )
    found = load_with(
        f'sys.modules["beanie_core"] = Wheel("{major}.{minor}.{patch - 1}")'
    )
    assert found is not None
    assert found["kind"] in IMPORT_ERRORS
    assert f"{major}.{minor}.{patch - 1} is installed" in found["text"]
    assert f"needs beanie-core {major}.{minor}.{patch}" in found["text"]
    assert (
        f"beanie-core>={major}.{minor}.{patch},<{major}.{minor + 1}"
        in (found["text"])
    )


def test_the_matching_wheel_is_returned():
    found = raised(
        set(),
        """
        import sys
        from beanie._odm.utils import core_loader

        class Wheel:
            pass

        major, minor, patch = core_loader.CORE_REQUIRES
        wheel = Wheel()
        wheel.__version__ = f"{major}.{minor}.{patch}"
        sys.modules["beanie_core"] = wheel
        assert core_loader.load_core() is wheel
        """,
    )
    assert found is None


def _version(path):
    """The package version of a Cargo.toml or pyproject.toml (the first
    `version = "..."` line; tomllib is not in Python 3.10)."""
    text = (ROOT / path).read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)
    assert match is not None
    return match.group(1)


def test_cargo_and_python_package_versions_agree():
    cargo = _version("rust/Cargo.toml")
    python = _version("rust/pyproject.toml")
    assert cargo == python


def test_the_version_beanie_requires_is_the_one_in_the_repository():
    version = _version("rust/Cargo.toml")
    assert tuple(int(part) for part in version.split(".")) == (
        core_loader.CORE_REQUIRES
    )


def test_the_wheel_workflow_builds_on_the_three_platforms():
    yaml = pytest.importorskip("yaml")

    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "beanie-core.yml").read_text(
            encoding="utf-8"
        )
    )
    jobs = workflow["jobs"]
    systems = jobs["wheels"]["strategy"]["matrix"]["os"]
    assert {"ubuntu-latest", "windows-latest", "macos-latest"} <= set(systems)
    assert "lint" in jobs
