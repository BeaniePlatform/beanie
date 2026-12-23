"""The browser scripts of the charts (`beanie/charts/static`), tested in jsdom and in a real browser.

`tests/charts/js` holds the tests: the contract of the markup, the behavior
(tooltip, legend, axis, keyboard, export, zoom), security greps over the script
text, the size budget, and the coverage gate of 95 percent (lines, branches,
functions). They need Node and the packages of `tests/charts/js` (`npm ci`
there); without them these tests are skipped, unless `BEANIE_REQUIRE_JSDOM=1`
is set (the CI does), then a missing Node or package fails. The real-browser
test skips on its own when no Edge or Chrome is found
(`BEANIE_REQUIRE_BROWSER=1` makes a missing browser a failure).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.charts.helpers import require_jsdom
from tests.charts.zoom_pages import write_pages
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature


def test_node_and_packages_are_there_when_the_ci_requires_them():
    node, c8 = require_jsdom(need_c8=True)
    assert node
    assert c8.exists()


@pytest.mark.slow
def test_the_scripts_pass_their_tests_with_95_percent_coverage(tmp_path: Path):
    _, c8 = require_jsdom(need_c8=True)
    pages_dir = tmp_path / "pages"
    pages_dir.mkdir()
    write_pages(pages_dir)
    cov_dir = tmp_path / "cov-out"
    env = dict(os.environ, BEANIE_ZOOM_PAGES=str(pages_dir))
    done = subprocess.run(
        [
            str(c8),
            "--include=beanie/charts/static/*.js",
            "--check-coverage",
            "--lines=95",
            "--branches=95",
            "--functions=95",
            "--reporter=text",
            "--reports-dir=" + str(cov_dir),
            "--temp-directory=" + str(cov_dir / "tmp"),
            "node",
            "--test",
            "tests/charts/js/script.test.js",
            "tests/charts/js/swap.test.js",
            "tests/charts/js/static.test.js",
            "tests/charts/js/types.test.js",
            "tests/charts/js/zoom.test.js",
        ],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "fail 0" in done.stdout


@pytest.mark.browser
@pytest.mark.slow
def test_the_scripts_work_in_a_real_browser_under_a_strict_policy():
    node, _ = require_jsdom()
    done = subprocess.run(
        [node, "--test", "tests/charts/js/browser.test.js"],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
