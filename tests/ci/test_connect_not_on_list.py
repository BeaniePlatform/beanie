"""BEANI-770 (rule 744, audit row 27, library part): the library call reads
no environment variable, so `beanie/platform/access/_connect.py` is not on the list of
`tests/ci/implicit_behavior_allowed.json`. `OLLAMA_BASE_URL` in the assistant
stays as a documented setting of the provider (class D, decision of the PM
2026-12-10) and its row says so."""

import json
from pathlib import Path

from tests.support.process import REPOSITORY

ALLOWED = Path(__file__).parent / "implicit_behavior_allowed.json"


def rows():
    return json.loads(ALLOWED.read_text("utf-8"))["entries"]


def test_the_connect_module_is_not_on_the_list():
    assert [
        r for r in rows() if r["file"] == "beanie/platform/access/_connect.py"
    ] == []


def test_the_assistant_variable_is_a_documented_setting():
    (row,) = [
        r for r in rows() if r["file"] == "beanie/platform/admin/_assistant.py"
    ]
    assert row["kind"] == "os.environ"
    assert "OLLAMA_BASE_URL" in row["decision"]
    assert not row["decision"].startswith("not classified")


ROOT = REPOSITORY


def test_the_notebook_page_says_the_database_comes_from_the_address():
    page = (ROOT / "docs/batteries/admin-notebook.md").read_text("utf-8")
    assert "does not read `BEANIE_DB`" in page
