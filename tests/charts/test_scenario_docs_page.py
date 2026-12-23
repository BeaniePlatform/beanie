"""
The code of docs/frame/charts.md. Every ```python block is run, and the
```text block after it is the output it must print. Blocks marked ```py are
shown on the page but need a database or write a file and are not run.
"""

from __future__ import annotations

import contextlib
import io
import re

import pytest

from beanie import charts
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario

PAGE = REPOSITORY / "docs" / "frame" / "charts.md"
TEXT = PAGE.read_text(encoding="utf-8")
BLOCK = re.compile(
    r"```python\n(?P<code>.*?)```\n(?:\n```text\n(?P<out>.*?)```\n)?", re.S
)


def test_the_page_has_runnable_blocks():
    assert len(list(BLOCK.finditer(TEXT))) >= 3


def test_the_blocks_run_in_order_and_print_what_the_page_shows():
    namespace: dict = {}
    checked = 0
    for match in BLOCK.finditer(TEXT):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            exec(compile(match["code"], str(PAGE), "exec"), namespace)
        if match["out"] is not None:
            assert out.getvalue().strip() == match["out"].strip()
            checked += 1
    assert checked >= 2


def test_the_page_names_every_public_function():
    for name in charts.__all__:
        if name in {"Chart", "ChartError", "ChartExtraError"}:
            continue
        assert f"`{name}(" in TEXT or f"`{name}`" in TEXT, name


def test_the_page_is_plain_ascii_text():
    assert TEXT.isascii()


def test_the_page_is_listed_in_the_docs_config():
    config = (REPOSITORY / "zensical.toml").read_text(encoding="utf-8")
    assert "frame/charts.md" in config
