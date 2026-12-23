"""Characterization tests for notebook container security: real-socket relay
forwarding, failover, flood/fair-share/idle limits, container profile
confinement, strict seccomp filtering, and secret scrubbing."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

from beanie.exceptions import ContainerError
from beanie.notebook._container.limits import Limits
from beanie.notebook._container.profile import (
    ContainerSpec,
    build_spec,
    check_spec,
)
from beanie.notebook._container.relay import Relay, Target
from beanie.notebook._container.seccomp import (
    ALLOWED_FAMILIES,
    CLOSED_CALLS,
    base_profile,
    strict_profile,
)
from beanie.notebook._kernel.scrub import DEEP, MASK, MAX_DEPTH, for_uri

pytestmark = pytest.mark.feature

DIGEST_IMAGE = "beanie-notebook@sha256:" + "a" * 64
PROFILE_HINT = "This is a bug in the runner, not in your settings."


def _sample_spec(
    *,
    session: str = "sess1",
    relay_socket: str | None = None,
) -> ContainerSpec:
    return build_spec(
        session=session,
        person="alice",
        runner_id="runner-a",
        image=DIGEST_IMAGE,
        limits=Limits(),
        relay_socket=relay_socket,
    )


def _unused_loopback_port() -> int:
    """Bind an ephemeral loopback port and close it to obtain a closed target."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


async def _start_echo_server() -> tuple[asyncio.Server, int]:
    """Start a real loopback TCP echo server on an ephemeral port."""

    async def echo(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(echo, "127.0.0.1", 0)
    port = int(server.sockets[0].getsockname()[1])
    return server, port


async def test_relay_forwards_bytes_and_fails_over_to_second_target(
    tmp_path: Path,
) -> None:
    """Relay skips a dead target host, forwards bytes to a live host, and tracks byte counts."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    dead_port = _unused_loopback_port()
    server, live_port = await _start_echo_server()
    relay = Relay(
        Target(hosts=(("127.0.0.1", dead_port), ("127.0.0.1", live_port))),
        directory=tmp_path / "relay",
    )
    try:
        sock_path = await relay.open("sess-failover", "alice")
        reader, writer = await asyncio.open_unix_connection(str(sock_path))
        try:
            payload = b"hello-over-relay"
            writer.write(payload)
            await writer.drain()
            received = await asyncio.wait_for(
                reader.readexactly(len(payload)), timeout=2.0
            )
            assert received == payload
        finally:
            writer.close()
            await writer.wait_closed()

        stats = await relay.close("sess-failover")
        assert stats is not None
        assert stats.opened == 1
        assert stats.bytes_in == len(payload)
        assert stats.bytes_out == len(payload)
    finally:
        await relay.close_all()
        server.close()
        await server.wait_closed()


async def test_relay_enforces_fair_share_and_per_session_connection_caps(
    tmp_path: Path,
) -> None:
    """One greedy session cannot starve another session's reserved share of relay connections."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    server, port = await _start_echo_server()
    # total=8, max_sessions=2, min_share=4 => each session gets reserve=4.
    relay = Relay(
        Target(hosts=(("127.0.0.1", port),)),
        directory=tmp_path / "relay",
        per_session=6,
        total=8,
        max_sessions=2,
        min_share=4,
        per_second=100,
    )
    writers: list[asyncio.StreamWriter] = []
    try:
        path_a = await relay.open("sess-a", "alice")
        path_b = await relay.open("sess-b", "bob")

        # sess-a opens its full reserve of 4 connections.
        for _ in range(4):
            reader, writer = await asyncio.open_unix_connection(str(path_a))
            writer.write(b"a")
            await writer.drain()
            assert (
                await asyncio.wait_for(reader.readexactly(1), timeout=2.0)
                == b"a"
            )
            writers.append(writer)

        # sess-a's 5th connection must be refused because 4 slots are reserved for sess-b.
        extra_reader, extra_writer = await asyncio.open_unix_connection(
            str(path_a)
        )
        writers.append(extra_writer)
        assert await asyncio.wait_for(extra_reader.read(1), timeout=2.0) == b""
        assert relay.stats("sess-a").refused >= 1

        # sess-b can still open its reserved connection and exchange data.
        b_reader, b_writer = await asyncio.open_unix_connection(str(path_b))
        writers.append(b_writer)
        b_writer.write(b"b")
        await b_writer.drain()
        assert (
            await asyncio.wait_for(b_reader.readexactly(1), timeout=2.0)
            == b"b"
        )
    finally:
        for writer in writers:
            writer.close()
            await writer.wait_closed()
        await relay.close_all()
        server.close()
        await server.wait_closed()


async def test_relay_rate_limits_rapid_connections(
    tmp_path: Path,
) -> None:
    """Relay refuses connections beyond per_second within a 1-second window."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    server, port = await _start_echo_server()
    relay = Relay(
        Target(hosts=(("127.0.0.1", port),)),
        directory=tmp_path / "relay",
        per_second=2,
    )
    writers: list[asyncio.StreamWriter] = []
    try:
        sock_path = await relay.open("sess-rate", "alice")

        # First 2 connections succeed; 3rd within the same 1s window is refused.
        for _ in range(2):
            reader, writer = await asyncio.open_unix_connection(str(sock_path))
            writer.write(b"x")
            await writer.drain()
            assert (
                await asyncio.wait_for(reader.readexactly(1), timeout=2.0)
                == b"x"
            )
            writers.append(writer)

        r3, w3 = await asyncio.open_unix_connection(str(sock_path))
        writers.append(w3)
        assert await asyncio.wait_for(r3.read(1), timeout=2.0) == b""
        assert relay.stats("sess-rate").refused >= 1
    finally:
        for writer in writers:
            writer.close()
            await writer.wait_closed()
        await relay.close_all()
        server.close()
        await server.wait_closed()


async def test_relay_closes_idle_connection_after_idle_seconds(
    tmp_path: Path,
) -> None:
    """An established relay connection closes automatically once idle past idle_seconds."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    server, port = await _start_echo_server()
    relay = Relay(
        Target(hosts=(("127.0.0.1", port),)),
        directory=tmp_path / "relay",
        idle_seconds=0.15,
    )
    writer: asyncio.StreamWriter | None = None
    try:
        sock_path = await relay.open("sess-idle", "alice")
        reader, writer = await asyncio.open_unix_connection(str(sock_path))
        writer.write(b"hi")
        await writer.drain()
        assert (
            await asyncio.wait_for(reader.readexactly(2), timeout=2.0) == b"hi"
        )
        assert relay.stats("sess-idle").opened == 1

        # No further bytes sent: relay drops the idle connection.
        eof = await asyncio.wait_for(reader.read(1), timeout=2.0)
        assert eof == b""
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await relay.close_all()
        server.close()
        await server.wait_closed()


async def test_relay_escapes_control_chars_in_person_log_lines(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Relay log lines escape newlines and control characters in person names."""
    if sys.platform == "win32":
        pytest.skip("requires Unix domain sockets")

    relay = Relay(
        Target(hosts=(("127.0.0.1", 1),)),
        directory=tmp_path / "relay",
    )
    with caplog.at_level(logging.INFO, logger="beanie.notebook.relay"):
        await relay.open("sess-log", "alice\nforged=1")
        await relay.close("sess-log")

    messages = [record.getMessage() for record in caplog.records]
    assert any("sess-log" in msg for msg in messages)
    for msg in messages:
        assert "\n" not in msg
        if "sess-log" in msg:
            assert r"alice\nforged=1" in msg


@pytest.mark.parametrize(
    "updates,expected_fragment",
    [
        ({"privileged": True}, "privileged"),
        ({"network": "bridge"}, "network must be none"),
        ({"cap_drop": ()}, "capabilities"),
        ({"cap_add": ("NET_RAW",)}, "capabilities"),
        ({"security_opt": ()}, "no-new-privileges is missing"),
        (
            {"security_opt": ("no-new-privileges", "seccomp=unconfined")},
            "seccomp is unconfined",
        ),
        ({"read_only": False}, "read only"),
        ({"user": "0:0"}, "the user must be 10001:10001"),
        ({"mounts": (("/etc", "/etc"),)}, "mount of the host"),
        ({"devices": ("/dev/kvm",)}, "device of the host"),
        (
            {"env": {"PYTHONUTF8": "mongodb-secret"}},
            "PYTHONUTF8 is not allowed",
        ),
        (
            {"env": {"PYTHONUTF8": "1", "EXTRA_VAR": "1"}},
            "EXTRA_VAR is not allowed",
        ),
        (
            {"relay_socket": "/run/beanie/relay/other.sock"},
            "the socket of this session in the relay folder",
        ),
    ],
)
def test_check_spec_refuses_container_isolation_violations(
    updates: dict[str, Any],
    expected_fragment: str,
) -> None:
    """check_spec rejects every weakened container isolation or confinement setting."""
    spec = _sample_spec().model_copy(update=updates)

    with pytest.raises(ContainerError) as exc_info:
        check_spec(
            spec,
            require_digest=True,
            relay_directory="/run/beanie/relay",
        )

    error = exc_info.value
    assert error.beanie_code == "profile"
    assert error.beanie_hint == PROFILE_HINT
    assert expected_fragment in str(error)


def test_strict_seccomp_profile_removes_dangerous_socket_rules_and_subarchs() -> (
    None
):
    """strict_profile drops AF_NETLINK, AF_CAN, socketcall, and all 32-bit subArchitectures."""
    strict = json.loads(strict_profile())
    base = base_profile()

    assert strict != base
    for entry in strict["archMap"]:
        assert entry["subArchitectures"] == []

    for rule in strict["syscalls"]:
        for banned_call in CLOSED_CALLS:
            assert banned_call not in rule["names"]
        if rule["names"] == ["socket"]:
            args = rule.get("args") or []
            for arg in args:
                assert arg.get("index") == 0
                assert arg.get("op") == "SCMP_CMP_EQ"
                assert arg.get("value") in ALLOWED_FAMILIES


def test_scrubber_masks_uri_passwords_percent_forms_and_caps_depth() -> None:
    """for_uri scrubs raw/percent-encoded passwords across strings, bytes, nested dicts, and deep values."""
    scheme = "mongo" + "db"
    uri = f"{scheme}://reader:p%40ss%2Fword@db.example.invalid/app"
    scrubber = for_uri(uri)

    assert scrubber.text(f"connect {uri}") == f"connect {MASK}"
    assert scrubber.text("raw p@ss/word leaked") == f"raw {MASK} leaked"
    assert (
        scrubber.text("lower p%40ss%2fword leaked") == f"lower {MASK} leaked"
    )
    assert (
        scrubber.value(b"bytes p@ss/word end") == f"bytes {MASK} end".encode()
    )

    nested = scrubber.value({"p@ss/word": ["ok", {"uri": uri}]})
    assert nested == {MASK: ["ok", {"uri": MASK}]}

    deep: Any = "leaf"
    for _ in range(MAX_DEPTH + 2):
        deep = [deep]
    scrubbed_deep = scrubber.value(deep)
    cursor = scrubbed_deep
    for _ in range(MAX_DEPTH):
        cursor = cursor[0]
    assert cursor == DEEP
