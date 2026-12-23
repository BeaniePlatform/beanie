"""The shared virtualenv is installed editable from the MAIN checkout. A run
started in a worktree must still import the worktree's `beanie` and `tests`;
a run from another folder may silently test the main checkout instead. This
fails loudly when that happens: start pytest in the root of the checkout, or
set PYTHONPATH=<checkout>:<checkout>/notebook (see tests/support/README.md)."""

from pathlib import Path

import pytest

import beanie
import tests

pytestmark = pytest.mark.unit


def test_beanie_is_imported_from_the_checkout_that_runs_the_tests(
    request: pytest.FixtureRequest,
):
    root = request.config.rootpath
    assert Path(beanie.__file__).resolve().is_relative_to(root), (
        f"beanie was imported from {beanie.__file__}, outside the rootdir "
        f"{root}: start pytest in the root of the checkout or set "
        "PYTHONPATH=<checkout>:<checkout>/notebook"
    )


def test_the_tests_package_is_the_one_of_the_checkout_that_runs_them(
    request: pytest.FixtureRequest,
):
    root = request.config.rootpath
    assert Path(tests.__file__).resolve().is_relative_to(root), (
        f"tests was imported from {tests.__file__}, outside the rootdir {root}"
    )
