"""Contract tests for notebook right warning wording and container login docs."""

from __future__ import annotations

import pytest

from beanie.notebook import _right as right
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

CONTAINER_DOC = (
    REPOSITORY / "docs" / "batteries" / "admin-notebook-container.md"
)


def test_warning_and_summary_state_collection_limits_apply_through_login() -> (
    None
):
    warning_lower = right.WARNING.lower()
    summary_lower = right.SUMMARY.lower()
    assert "IGNORES" not in right.WARNING
    assert "ignores" not in warning_lower
    assert "limits of this role do not apply" not in summary_lower
    assert "apply through" in warning_lower
    assert "mongodb login" in warning_lower
    assert "collection" in warning_lower
    assert "sensitive fields" in warning_lower
    assert "not logged one by one" in warning_lower
    assert "apply through" in summary_lower
    assert "login" in summary_lower
    assert "collection" in summary_lower


def test_second_line_states_limits_apply_through_login() -> None:
    line = right.second_line(
        ["collections (selected: orders)", "mode (read-only)"]
    )
    assert line is not None
    line_lower = line.lower()
    assert "ignores" not in line_lower
    assert "apply through" in line_lower
    assert "login" in line_lower
    assert "collections (selected: orders)" in line


def test_container_docs_require_named_login_without_server_fallback() -> None:
    text = " ".join(CONTAINER_DOC.read_text(encoding="utf-8").split()).lower()
    assert "a role without a name gets the default login" not in text
    assert "a role without a login name gets the default login" not in text
    assert (
        "saving the role again without the option takes the name away"
        not in text
    )
    assert "--notebook-login" in text
    assert "must name" in text
    assert "apply through" in text
