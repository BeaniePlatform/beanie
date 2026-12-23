"""The MCP page says what a client sees when its token is revoked before the
response started, and where the note about a lowered mode goes."""

from tests.support.process import REPOSITORY


def _page() -> str:
    path = REPOSITORY / "docs" / "batteries" / "mcp-server.md"
    return " ".join(path.read_text(encoding="utf-8").split())


def test_a_stream_revoked_before_its_response_started_gets_401() -> None:
    assert (
        "A request whose token is revoked before the response has started "
        "gets `401`" in _page()
    )


def test_the_lowered_mode_note_is_a_warning_of_the_mcp_logger() -> None:
    assert (
        "the server writes a `WARNING` on the logger "
        "`beanie.platform.mcp`" in _page()
    )
