"""Contract tests for the public API surface of `beanie.platform.mcp`."""

import pytest

import beanie.platform.mcp
from beanie.platform.mcp import McpConfig, open_session
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract

pytest.importorskip("mcp")

PUBLIC_NAMES = ["McpConfig", "open_session"]


def test_public_names_import_from_package() -> None:
    assert McpConfig.__name__ == "McpConfig"
    assert callable(open_session)


def test_package_all_lists_exact_public_names() -> None:
    assert sorted(beanie.platform.mcp.__all__) == PUBLIC_NAMES


def test_public_names_report_package_as_their_module() -> None:
    assert McpConfig.__module__ == "beanie.platform.mcp"
    assert open_session.__module__ == "beanie.platform.mcp"


def test_mcp_docs_import_from_public_package() -> None:
    text = (REPOSITORY / "docs" / "batteries" / "mcp.md").read_text(
        encoding="utf-8"
    )
    assert "from beanie.platform.mcp import McpConfig, open_session" in text
    assert "beanie.platform.mcp._runtime" not in text
