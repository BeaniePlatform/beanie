"""Feature tests for notebook container runtime profile limits and non-root relay sockets."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
from pathlib import Path

import pytest

from beanie.exceptions import ContainerError
from beanie.notebook._container.bridge import DIED, Bridge
from beanie.notebook._container.engine import create_arguments, ulimits
from beanie.notebook._container.executor import Channel
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.limits import DEFAULTS, Limits
from beanie.notebook._container.profile import (
    MAX_SHM_BYTES,
    MB,
    SHM_BYTES,
    ContainerSpec,
    build_spec,
    check_spec,
)
from beanie.notebook._container.relay import Relay, Target
from beanie.notebook._container.sessions import (
    RunnerConfig,
    SessionTable,
)
from beanie.notebook._kernel import protocol

pytestmark = pytest.mark.feature

DIGEST_IMAGE = "beanie-notebook@sha256:" + "a" * 64
PROFILE_HINT = "This is a bug in the runner, not in your settings."


def _sample_spec(limits: Limits | None = None) -> ContainerSpec:
    return build_spec(
        session="sess1",
        person="alice",
        runner_id="runner-a",
        image=DIGEST_IMAGE,
        limits=limits or Limits(),
    )


def test_ulimits_omits_shared_nproc_and_keeps_per_container_pids_limit() -> (
    None
):
    """Per-container cgroup pids_limit replaces host-UID-shared RLIMIT_NPROC."""
    default_spec = _sample_spec()
    check_spec(default_spec, require_digest=True)

    assert ulimits(default_spec) == [
        ("nofile", default_spec.nofile, default_spec.nofile)
    ]
    assert default_spec.nofile == 1024
    assert default_spec.pids_limit == DEFAULTS.pids
    assert create_arguments(default_spec)["pids_limit"] == DEFAULTS.pids

    custom_spec = _sample_spec(Limits(pids=64))
    check_spec(custom_spec, require_digest=True)

    assert ulimits(custom_spec) == [
        ("nofile", custom_spec.nofile, custom_spec.nofile)
    ]
    assert custom_spec.pids_limit == 64
    assert create_arguments(custom_spec)["pids_limit"] == 64


@pytest.mark.parametrize("bad_pids", [0, -1])
def test_check_spec_rejects_non_positive_pids_limit(bad_pids: int) -> None:
    """Profile check rejects zero and negative pids_limit with profile code and hint."""
    spec = _sample_spec().model_copy(update={"pids_limit": bad_pids})

    with pytest.raises(ContainerError) as exc_info:
        check_spec(spec, require_digest=True)

    error = exc_info.value
    assert error.beanie_code == "profile"
    assert error.beanie_hint == PROFILE_HINT
    assert (
        str(error)
        == "the container profile breaks the rules: the pids limit is missing"
    )


@pytest.mark.parametrize("bad_nofile", [0, -1])
def test_check_spec_rejects_non_positive_nofile_without_nproc_wording(
    bad_nofile: int,
) -> None:
    """Profile check rejects zero and negative nofile with file-limit-only message."""
    spec = _sample_spec().model_copy(update={"nofile": bad_nofile})

    with pytest.raises(ContainerError) as exc_info:
        check_spec(spec, require_digest=True)

    error = exc_info.value
    assert error.beanie_code == "profile"
    assert error.beanie_hint == PROFILE_HINT
    assert (
        str(error)
        == "the container profile breaks the rules: the file limit (ulimit) must be above zero"
    )


async def _assert_live_socket(path: Path) -> None:
    """Verify `path` is a real listening Unix socket with mode 0o666."""
    info = os.lstat(path)
    assert stat.S_ISSOCK(info.st_mode)
    assert stat.S_IMODE(info.st_mode) == 0o666
    _reader, writer = await asyncio.open_unix_connection(str(path))
    writer.close()
    await writer.wait_closed()


async def test_relay_open_succeeds_for_non_root_runner_without_chown(
    tmp_path: Path,
) -> None:
    """A non-root runner opens a connectable 0o666 Unix socket inside a 0o700 folder."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    relay_dir = tmp_path / "relay"
    relay = Relay(
        Target(hosts=(("db.example.invalid", 1),)),
        directory=relay_dir,
    )
    try:
        path = await relay.open("sess1", "alice")
        assert stat.S_IMODE(os.lstat(relay_dir).st_mode) == 0o700
        await _assert_live_socket(path)
    finally:
        await relay.close("sess1")

    assert not (relay_dir / "sess1.sock").exists()


async def test_relay_open_tightens_wide_directory_and_refuses_symlink(
    tmp_path: Path,
) -> None:
    """A pre-existing wide relay folder is tightened to 0o700; a symlink folder is refused."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    wide_dir = tmp_path / "wide-relay"
    wide_dir.mkdir(mode=0o755)
    os.chmod(wide_dir, 0o755)

    relay = Relay(
        Target(hosts=(("db.example.invalid", 1),)),
        directory=wide_dir,
    )
    try:
        path = await relay.open("sess1", "alice")
        assert stat.S_IMODE(os.lstat(wide_dir).st_mode) == 0o700
        await _assert_live_socket(path)
    finally:
        await relay.close("sess1")

    target_dir = tmp_path / "real-relay"
    target_dir.mkdir(mode=0o700)
    link_dir = tmp_path / "link-relay"
    link_dir.symlink_to(target_dir)

    symlink_relay = Relay(
        Target(hosts=(("db.example.invalid", 1),)),
        directory=link_dir,
    )
    with pytest.raises(ContainerError) as exc_info:
        await symlink_relay.open("sess2", "alice")

    error = exc_info.value
    assert error.beanie_code == "engine"
    assert (
        error.beanie_hint
        == "Use a folder that the user of the runner owns (not a link)."
    )
    assert "not a folder of this user" in str(error)


async def test_session_table_start_with_real_relay_succeeds_as_non_root(
    tmp_path: Path,
) -> None:
    """SessionTable opens a real connectable relay socket when run as a non-root user."""
    if sys.platform == "win32" or os.getuid() == 0:
        pytest.skip("requires a non-root Unix user")

    relay_dir = tmp_path / "relay"
    relay = Relay(
        Target(hosts=(("db.example.invalid", 1),)),
        directory=relay_dir,
    )
    executor = FakeExecutor()
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
        relay_directory=str(relay_dir),
    )
    table = SessionTable(executor, config, relay=relay)
    session = await table.start("alice", "nb-1")
    try:
        socket_path_str = table.relay_socket(session.id)
        assert socket_path_str is not None
        socket_path = Path(socket_path_str)
        assert stat.S_IMODE(os.lstat(relay_dir).st_mode) == 0o700
        await _assert_live_socket(socket_path)
    finally:
        await table.stop(session.id, "stop")

    assert not socket_path.exists()


def test_profile_sets_bounded_shm_size_and_passes_it_to_create_arguments() -> (
    None
):
    """Profile sets an explicit 16 MB /dev/shm limit and forwards shm_size to Docker."""
    spec = _sample_spec()
    check_spec(spec, require_digest=True)

    assert SHM_BYTES == 16 * MB
    assert MAX_SHM_BYTES == 16 * MB
    assert spec.shm_bytes == SHM_BYTES
    assert create_arguments(spec)["shm_size"] == SHM_BYTES


@pytest.mark.parametrize("bad_shm", [0, -1, MAX_SHM_BYTES + 1])
def test_check_spec_rejects_missing_or_oversized_shm_bytes(
    bad_shm: int,
) -> None:
    """Profile check rejects zero, negative, and oversized shm_bytes."""
    spec = _sample_spec().model_copy(update={"shm_bytes": bad_shm})

    with pytest.raises(ContainerError) as exc_info:
        check_spec(spec, require_digest=True)

    error = exc_info.value
    assert error.beanie_code == "profile"
    assert error.beanie_hint == PROFILE_HINT
    assert (
        str(error) == "the container profile breaks the rules: "
        "the shared memory (/dev/shm) must be set and at most 16 MB"
    )


class _QueueChannel(Channel):
    """In-memory line channel for driving Bridge protocol behavior directly."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sent: list[bytes] = []
        self.closed = False

    async def read_line(self) -> bytes | None:
        return await self.incoming.get()

    async def write_line(self, line: bytes) -> None:
        self.sent.append(line)

    async def close(self) -> None:
        self.closed = True


async def test_bridge_escapes_ansi_and_control_characters_in_logs() -> None:
    """Bridge escapes ESC, newlines, carriage returns, and DEL in cell log lines."""
    channel = _QueueChannel()
    stopped: list[str] = []

    async def on_stop(reason: str) -> None:
        await asyncio.sleep(0)
        stopped.append(reason)

    bridge = Bridge(channel, on_stop=on_stop)
    channel.incoming.put_nowait(
        protocol.encode(protocol.ready()).rstrip(b"\n")
    )
    channel.incoming.put_nowait(
        protocol.encode(
            protocol.notification(
                protocol.Method.LOG,
                {
                    "level": "warn\x1b[31m\n",
                    "text": "ok\x1b[2J\r\nforged\x00line\x7f",
                },
            )
        ).rstrip(b"\n")
    )
    try:
        await bridge.start(timeout=2.0)
        for _ in range(50):
            if bridge.logs:
                break
            await asyncio.sleep(0.01)
        assert len(bridge.logs) == 1
        entry = bridge.logs[0]
        assert entry["level"] == r"warn\x1b[31m\n"
        assert entry["text"] == r"ok\x1b[2J\r\nforged\x00line\x7f"
        assert "\x1b" not in entry["text"]
        assert "\n" not in entry["text"]
        assert "\r" not in entry["text"]
        assert "\x7f" not in entry["text"]
    finally:
        await bridge.close()


async def test_bridge_reports_died_when_pipe_reaches_eof_during_cell_run() -> (
    None
):
    """Pipe EOF while a cell is running resolves the cell as died and triggers on_stop."""
    channel = _QueueChannel()
    stopped: list[str] = []

    async def on_stop(reason: str) -> None:
        await asyncio.sleep(0)
        stopped.append(reason)

    bridge = Bridge(channel, on_stop=on_stop)
    channel.incoming.put_nowait(
        protocol.encode(protocol.ready()).rstrip(b"\n")
    )
    try:
        await bridge.start(timeout=2.0)
        run_task = asyncio.create_task(
            bridge.run("c1", "import time; time.sleep(60)", timeout=5.0)
        )
        for _ in range(50):
            if channel.sent:
                break
            await asyncio.sleep(0.01)
        assert len(channel.sent) == 1
        channel.incoming.put_nowait(None)
        result = await run_task
        assert result.status == "died"
        assert result.note == DIED
        assert stopped == ["died"]
    finally:
        await bridge.close()
