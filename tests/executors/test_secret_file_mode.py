"""Unit tests for container read-only secret file mode handling in `read_secret_file`."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import click
import pytest

from beanie.executors._common import is_secret_mode_allowed, read_secret_file

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_local_writable_fs_allows_owner_only_modes(mode: int) -> None:
    assert (
        is_secret_mode_allowed(mode, read_only_fs=False, owned_by_self=True)
        is True
    )


@pytest.mark.parametrize(
    "mode",
    [0o644, 0o640, 0o604, 0o660, 0o666, 0o755, 0o444, 0o440, 0o404],
)
def test_local_writable_fs_refuses_group_or_other_modes_when_owned_by_self(
    mode: int,
) -> None:
    assert (
        is_secret_mode_allowed(mode, read_only_fs=False, owned_by_self=True)
        is False
    )


@pytest.mark.parametrize(
    "mode", [0o444, 0o440, 0o404, 0o400, 0o600, 0o644, 0o640]
)
@pytest.mark.parametrize("owned_by_self", [False, True])
def test_readonly_mount_allows_non_writable_group_other_secret_modes(
    mode: int, owned_by_self: bool
) -> None:
    assert (
        is_secret_mode_allowed(
            mode, read_only_fs=True, owned_by_self=owned_by_self
        )
        is True
    )


@pytest.mark.parametrize("mode", [0o660, 0o666, 0o464, 0o446, 0o755, 0o555])
@pytest.mark.parametrize("read_only_fs", [False, True])
@pytest.mark.parametrize("owned_by_self", [False, True])
def test_group_or_world_writable_or_executable_modes_are_always_refused(
    mode: int, read_only_fs: bool, owned_by_self: bool
) -> None:
    assert (
        is_secret_mode_allowed(
            mode, read_only_fs=read_only_fs, owned_by_self=owned_by_self
        )
        is False
    )


@pytest.mark.parametrize("mode", [0o444, 0o440, 0o404, 0o400])
def test_non_owner_readonly_file_is_allowed_for_container_secrets(
    mode: int,
) -> None:
    assert (
        is_secret_mode_allowed(mode, read_only_fs=False, owned_by_self=False)
        is True
    )


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604])
def test_non_owner_owner_writable_file_on_writable_fs_is_refused(
    mode: int,
) -> None:
    assert (
        is_secret_mode_allowed(mode, read_only_fs=False, owned_by_self=False)
        is False
    )


@pytest.mark.parametrize("mode", [0o444, 0o440, 0o644, 0o660, 0o666])
def test_read_secret_file_refuses_broad_local_file_with_chmod_hint(
    tmp_path: Path, mode: int
) -> None:
    path = tmp_path / "secret.txt"
    path.write_text("top-secret\n", encoding="utf-8")
    path.chmod(mode)
    with pytest.raises(click.ClickException) as raised:
        read_secret_file(str(path), "token file")
    assert raised.value.message == (
        f"the token file {path} can be read by other users: `chmod 600 {path}`"
    )


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_read_secret_file_allows_strict_local_modes(
    tmp_path: Path, mode: int
) -> None:
    path = tmp_path / "secret.txt"
    path.write_text("  top-secret  \n", encoding="utf-8")
    path.chmod(mode)
    try:
        assert read_secret_file(str(path), "token file") == "top-secret"
    finally:
        path.chmod(0o600)


@pytest.mark.skipif(
    not sys.platform.startswith("linux")
    or not hasattr(os, "geteuid")
    or os.geteuid() == 0,
    reason="requires non-root Linux with /proc/version (0444 owned by root)",
)
def test_read_secret_file_allows_real_non_owner_readonly_file() -> None:
    text = read_secret_file("/proc/version", "token file")
    assert text
    assert "Linux" in text


@pytest.mark.skipif(
    not sys.platform.startswith("linux")
    or not hasattr(os, "geteuid")
    or os.geteuid() == 0,
    reason="requires non-root Linux with /etc/passwd (0644 owned by root)",
)
def test_read_secret_file_refuses_real_non_owner_writable_file_without_chmod_hint() -> (
    None
):
    with pytest.raises(click.ClickException) as raised:
        read_secret_file("/etc/passwd", "token file")
    msg = raised.value.message
    assert "/etc/passwd" in msg
    assert "token file" in msg
    assert "chmod 600" not in msg
    assert "read-only" in msg.lower() or "owner" in msg.lower()
