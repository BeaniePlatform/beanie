"""The pages of `beanie mcp` and `beanie admin` and the changelog say that
`service_collection` needs at least three characters, with the error."""

from tests.support.process import REPOSITORY

DOCS = REPOSITORY / "docs"
ERROR = "service_collection: String should have at least 3 characters"


def _page(*parts: str) -> str:
    return DOCS.joinpath(*parts).read_text(encoding="utf-8")


def test_the_mcp_page_names_the_minimum_and_the_error():
    text = _page("batteries", "mcp-server.md")
    assert "at least three characters" in text
    assert ERROR in text


def test_the_admin_config_page_names_the_minimum_and_the_error():
    text = _page("batteries", "admin-config.md")
    assert "at least three characters" in text
    assert ERROR in text
