"""The zoom of the charts script against the real output, in jsdom."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.charts.helpers import require_jsdom
from tests.charts.zoom_pages import write_pages
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature


def test_the_zoom_works_on_the_real_output(tmp_path: Path):
    node, _ = require_jsdom()
    write_pages(tmp_path)
    done = subprocess.run(
        [node, "--test", "tests/charts/js/zoom.test.js"],
        cwd=REPOSITORY,
        env=dict(os.environ, BEANIE_ZOOM_PAGES=str(tmp_path)),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-8000:] + done.stderr[-2000:]
    assert "skipped 0" in done.stdout
