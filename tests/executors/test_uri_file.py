"""Unit tests for `--connection-string-file` reading via `read_secret_file`."""

from __future__ import annotations

from pathlib import Path

import click
import pytest

from beanie.executors._common import uri_from_flags
from beanie.executors.migrate import _uri_from_options

pytestmark = pytest.mark.unit

SAMPLE_URI = "://".join(("mongodb", "user:password@host/"))
PLAIN_URI = "://".join(("mongodb", "host/"))


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660, 0o666, 0o755])
def test_a_connection_string_file_that_others_can_read_is_refused(
    tmp_path: Path, mode: int
) -> None:
    path = tmp_path / "uri.txt"
    path.write_text(f"{SAMPLE_URI}\n", encoding="utf-8")
    path.chmod(mode)
    with pytest.raises(click.ClickException) as raised:
        uri_from_flags(None, None, str(path))
    assert raised.value.message == (
        f"the connection string file {path} can be read by other users: "
        f"`chmod 600 {path}`"
    )


def test_the_refusal_of_the_migrations_is_a_usage_error(
    tmp_path: Path,
) -> None:
    path = tmp_path / "uri.txt"
    path.write_text(f"{PLAIN_URI}\n", encoding="utf-8")
    path.chmod(0o644)
    with pytest.raises(click.UsageError, match="chmod 600"):
        _uri_from_options(None, None, str(path))


def test_a_file_only_the_user_can_read_gives_its_text(tmp_path: Path) -> None:
    path = tmp_path / "uri.txt"
    path.write_text(f"  {PLAIN_URI}\n", encoding="utf-8")
    path.chmod(0o600)
    assert uri_from_flags(None, None, str(path)) == PLAIN_URI


def test_a_missing_connection_string_file_is_named(tmp_path: Path) -> None:
    with pytest.raises(click.ClickException) as raised:
        uri_from_flags(None, None, str(tmp_path / "nope"))
    assert raised.value.message.startswith(
        f"cannot read the connection string file {tmp_path / 'nope'}: "
    )


@pytest.mark.parametrize(
    "uri, uri_env, uri_file, expected_flags",
    [
        (
            PLAIN_URI,
            None,
            "/tmp/uri.txt",
            ("--connection-string", "--connection-string-file"),
        ),
        (
            PLAIN_URI,
            "BEANIE_URI",
            None,
            ("--connection-string", "--connection-string-env"),
        ),
        (
            None,
            "BEANIE_URI",
            "/tmp/uri.txt",
            ("--connection-string-file", "--connection-string-env"),
        ),
        (
            PLAIN_URI,
            "BEANIE_URI",
            "/tmp/uri.txt",
            (
                "--connection-string",
                "--connection-string-file",
                "--connection-string-env",
            ),
        ),
    ],
)
def test_uri_from_flags_refuses_conflicting_flags_with_usage_error(
    uri: str | None,
    uri_env: str | None,
    uri_file: str | None,
    expected_flags: tuple[str, ...],
) -> None:
    with pytest.raises(click.UsageError) as raised:
        uri_from_flags(uri, uri_env, uri_file)
    for flag in expected_flags:
        assert flag in raised.value.message
    assert "only one" in raised.value.message.lower()
