"""Feature tests ensuring malformed MongoDB connection strings produce a fixed
clean CLI error with a `quote_plus` hint and never leak password fragments or
raw `ValueError` tracebacks."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from beanie.executors.cli import cli

pytestmark = pytest.mark.feature

pytest.importorskip("fastapi")
pytest.importorskip("mcp")


def _uri(rest: str) -> str:
    return "://".join(("mongodb", rest))


BAD_URIS = [
    # Raises pymongo.errors.InvalidURI ("Bad database name")
    (_uri("u:pa/sswordtail@dbhost/app"), ("sswordtail", "pa/sswordtail")),
    # Raises pymongo.errors.InvalidURI (unescaped ':' in password)
    (_uri("u:pa:sswordtail@dbhost/app"), ("sswordtail", "pa:sswordtail")),
    # Raises ValueError ("Port contains non-digit characters...")
    (_uri("u:pa/s.s@db.example/app"), ("s.s", "pa/s.s")),
    # Raises ValueError ("Port must be an integer between 0 and 65535")
    (_uri("db.example:99999/app"), ()),
    # Raises ValueError (malformed IPv6 literal)
    (_uri("[::1/app"), ()),
]

CLI_COMMANDS = [
    ["inspect"],
    ["mcp", "--models", "uri_error_models"],
    ["admin", "user", "list"],
    ["admin", "history", "retain", "--ttl", "90d", "--dry-run"],
    ["compat", "check", "--models", "uri_error_models"],
]


@pytest.mark.parametrize("uri, secrets", BAD_URIS)
@pytest.mark.parametrize("command", CLI_COMMANDS)
def test_bad_uri_exits_cleanly_with_hint_and_no_password_leak(
    uri: str,
    secrets: tuple[str, ...],
    command: list[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "uri_error_models.py").write_text(
        "from beanie import Document\n\n\nclass Note(Document):\n    n: int = 0\n",
        encoding="utf-8",
    )
    result = CliRunner(env={"BEANIE_URI": uri}).invoke(
        cli, ["--root", str(tmp_path), *command]
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert not isinstance(result.exception, ValueError)
    assert "Traceback" not in result.output
    assert "the connection string cannot be read" in result.output
    assert "quote_plus" in result.output
    for secret in secrets:
        assert secret not in result.output
