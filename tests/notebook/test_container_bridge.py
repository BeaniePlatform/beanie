"""Feature tests for container bridge lifecycle, seccomp allowlist, and Docker engine channel."""

from __future__ import annotations

import asyncio
import json
import socket
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import docker.errors
import pytest

from beanie.exceptions import BeanieError, ContainerError
from beanie.notebook._container.bridge import SESSION_ERROR_TEXT, Bridge
from beanie.notebook._container.engine import (
    FRAME_CAP,
    LINE_LIMIT,
    QUEUE_SIZE,
    DockerChannel,
    DockerExecutor,
    read_frames,
)
from beanie.notebook._container.executor import Channel
from beanie.notebook._container.seccomp import (
    base_profile,
    strict_profile,
)
from beanie.notebook._kernel import protocol
from beanie.notebook._kernel.scrub import MASK, Scrubber

pytestmark = pytest.mark.feature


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


def _frame(stream: int, payload: bytes) -> bytes:
    """Build one Docker multiplexed attach stream frame."""
    return struct.pack(">BxxxL", stream, len(payload)) + payload


# -- Bridge.start early failure wakeup ----------------------------------------


async def test_bridge_start_wakes_immediately_when_channel_closes_before_ready() -> (
    None
):
    """Bridge.start fails immediately with the real death reason when EOF arrives before ready."""
    channel = _QueueChannel()
    stopped: list[str] = []

    async def on_stop(reason: str) -> None:
        await asyncio.sleep(0)
        stopped.append(reason)

    bridge = Bridge(channel, on_stop=on_stop)
    channel.incoming.put_nowait(None)

    started = time.monotonic()
    try:
        with pytest.raises(ContainerError) as exc_info:
            await asyncio.wait_for(bridge.start(timeout=10.0), timeout=1.0)
        elapsed = time.monotonic() - started
        assert elapsed < 1.0
        error = exc_info.value
        assert error.beanie_code == "gone"
        assert "ended" in str(error).lower()
        assert "did not start in time" not in str(error)
        assert "log of the container" in (error.beanie_hint or "").lower()
        assert stopped == ["died"]
    finally:
        await bridge.close()


async def test_bridge_start_wakes_immediately_on_protocol_error_before_ready() -> (
    None
):
    """Bridge.start wakes immediately when the kernel sends invalid JSON before ready."""
    channel = _QueueChannel()
    stopped: list[str] = []

    async def on_stop(reason: str) -> None:
        await asyncio.sleep(0)
        stopped.append(reason)

    bridge = Bridge(channel, on_stop=on_stop)
    channel.incoming.put_nowait(b"{not valid json")

    started = time.monotonic()
    try:
        with pytest.raises(ContainerError) as exc_info:
            await asyncio.wait_for(bridge.start(timeout=10.0), timeout=1.0)
        elapsed = time.monotonic() - started
        assert elapsed < 1.0
        error = exc_info.value
        assert error.beanie_code == "protocol"
        assert "protocol" in str(error).lower()
        assert "did not start in time" not in str(error)
        assert "image" in (error.beanie_hint or "").lower()
        assert stopped == ["protocol"]
    finally:
        await bridge.close()


async def test_bridge_start_wakes_immediately_on_session_error_before_ready() -> (
    None
):
    """Bridge.start wakes immediately with the kernel's session.error message before ready."""
    channel = _QueueChannel()
    stopped: list[str] = []

    async def on_stop(reason: str) -> None:
        await asyncio.sleep(0)
        stopped.append(reason)

    bridge = Bridge(channel, on_stop=on_stop)
    channel.incoming.put_nowait(
        protocol.encode(
            protocol.notification(
                protocol.Method.SESSION_ERROR,
                {"text": "models failed to load: missing collection"},
            )
        ).rstrip(b"\n")
    )

    started = time.monotonic()
    try:
        with pytest.raises(ContainerError) as exc_info:
            await asyncio.wait_for(bridge.start(timeout=10.0), timeout=1.0)
        elapsed = time.monotonic() - started
        assert elapsed < 1.0
        error = exc_info.value
        assert error.beanie_code == "engine"
        assert "did not start in time" not in str(error)
        assert "models failed to load: missing collection" in str(error)
        assert "log of the container" in (error.beanie_hint or "").lower()
        assert stopped == ["models"]
    finally:
        await bridge.close()


# -- Bridge.run cancellation and late cell.done -------------------------------


async def test_bridge_run_cancellation_sends_cell_cancel_and_ignores_late_cell_done() -> (
    None
):
    """Cancelling Bridge.run sends cell.cancel, ignores one late cell.done, and still rejects bogus cell.done."""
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
            bridge.run("c1", "slow_work()", timeout=10.0)
        )
        for _ in range(50):
            if channel.sent:
                break
            await asyncio.sleep(0.01)
        assert len(channel.sent) == 1
        req = protocol.decode(channel.sent[0])
        assert req.method == protocol.Method.CELL_RUN
        assert req.id is not None

        # Kernel acknowledges cell start before cancellation.
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.response(req.id, {"started": True})
            ).rstrip(b"\n")
        )
        await asyncio.sleep(0.02)

        run_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run_task

        # cell.cancel must have been sent to the kernel.
        sent_methods = [protocol.decode(raw).method for raw in channel.sent]
        assert protocol.Method.CELL_CANCEL in sent_methods

        # Kernel finishes and sends late cell.done for the cancelled cell.
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.notification(
                    protocol.Method.CELL_DONE,
                    {"id": "c1", "status": "stopped", "outputs": []},
                )
            ).rstrip(b"\n")
        )
        await asyncio.sleep(0.05)

        assert stopped == []

        # Subsequent cell on the same bridge runs cleanly.
        next_task = asyncio.create_task(bridge.run("c2", "2 + 2", timeout=5.0))
        for _ in range(50):
            if len(channel.sent) >= 3:
                break
            await asyncio.sleep(0.01)
        req2 = protocol.decode(channel.sent[-1])
        assert req2.method == protocol.Method.CELL_RUN
        assert req2.id is not None
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.response(req2.id, {"started": True})
            ).rstrip(b"\n")
        )
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.notification(
                    protocol.Method.CELL_DONE,
                    {
                        "id": "c2",
                        "status": "ok",
                        "outputs": [{"type": "text", "text": "4"}],
                    },
                )
            ).rstrip(b"\n")
        )
        result = await next_task
        assert result.status == "ok"
        assert result.outputs == [{"type": "text", "text": "4"}]
        assert stopped == []

        # A duplicate cell.done for already-retired 'c1' (or unrelated 'other')
        # must still trigger ProtocolError and end the session with 'protocol'.
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.notification(
                    protocol.Method.CELL_DONE,
                    {"id": "c1", "status": "ok", "outputs": []},
                )
            ).rstrip(b"\n")
        )
        for _ in range(50):
            if stopped:
                break
            await asyncio.sleep(0.01)
        assert stopped == ["protocol"]
    finally:
        await bridge.close()


async def test_bridge_run_cancellation_before_kernel_ack_ignores_late_response_and_done() -> (
    None
):
    """Cancelling Bridge.run before kernel response ignores late response/done but still rejects unmatched ids."""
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
            bridge.run("c1", "slow_work()", timeout=10.0)
        )
        for _ in range(50):
            if channel.sent:
                break
            await asyncio.sleep(0.01)
        req = protocol.decode(channel.sent[0])
        assert req.id is not None

        # Cancel before the kernel has sent its response to cell.run.
        run_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run_task

        sent_methods = [protocol.decode(raw).method for raw in channel.sent]
        assert protocol.Method.CELL_CANCEL in sent_methods

        # Late response followed by late cell.done must not trigger ProtocolError.
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.response(req.id, {"started": True})
            ).rstrip(b"\n")
        )
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.notification(
                    protocol.Method.CELL_DONE,
                    {"id": "c1", "status": "stopped", "outputs": []},
                )
            ).rstrip(b"\n")
        )
        await asyncio.sleep(0.05)

        assert stopped == []

        # An unmatched response id must still trigger ProtocolError -> on_stop('protocol').
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.response(99999, {"started": True})
            ).rstrip(b"\n")
        )
        for _ in range(50):
            if stopped:
                break
            await asyncio.sleep(0.01)
        assert stopped == ["protocol"]
    finally:
        await bridge.close()


class _FailOnCancelChannel(_QueueChannel):
    """Channel whose write_line fails when sending cell.cancel."""

    async def write_line(self, line: bytes) -> None:
        if protocol.decode(line).method == protocol.Method.CELL_CANCEL:
            raise ContainerError("pipe broken", "gone", hint="Restart.")
        await super().write_line(line)


async def test_bridge_run_cancellation_edge_cases_and_close_eof(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Cancellation handles failing cell.cancel, already-done cell, and EOF during close."""
    # 1. Failing write_line on cell.cancel logs warning and still raises CancelledError.
    channel = _FailOnCancelChannel()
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
            bridge.run("c1", "slow()", timeout=10.0)
        )
        for _ in range(50):
            if channel.sent:
                break
            await asyncio.sleep(0.01)
        with caplog.at_level("WARNING"):
            run_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await run_task
        assert any(
            "cancel notification failed" in r.message for r in caplog.records
        )

        # 2. Cancelling in the same tick after cell.done resolves skips cancel cleanly.
        run_task2 = asyncio.create_task(
            bridge.run("c2", "fast()", timeout=10.0)
        )
        for _ in range(50):
            if len(channel.sent) >= 2:
                break
            await asyncio.sleep(0.01)
        req2 = protocol.decode(channel.sent[-1])
        assert req2.id is not None
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.response(req2.id, {"started": True})
            ).rstrip(b"\n")
        )
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.notification(
                    protocol.Method.CELL_DONE,
                    {"id": "c2", "status": "ok", "outputs": []},
                )
            ).rstrip(b"\n")
        )
        # Wait until _route sets cell.done, then cancel before run_task2 resumes.
        for _ in range(50):
            cell = bridge._cells.get("main")
            if cell is not None and cell.done.done():
                break
            await asyncio.sleep(0)
        run_task2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run_task2

        # 3. _finish while _closing is True does not invoke on_stop.
        bridge._closing = True
        await bridge._finish("died", "closed")
        assert stopped == []
    finally:
        await bridge.close()


# -- Bridge kernel error response scrubbing, escaping, truncation, and code ---


@pytest.mark.parametrize(
    "rpc_code,expected_beanie_code",
    [
        (protocol.ErrorCode.LIMIT, "limit"),
        (protocol.ErrorCode.GONE, "gone"),
        (protocol.ErrorCode.INVALID_PARAMS, "request"),
        (protocol.ErrorCode.POLICY, "policy"),
    ],
)
async def test_bridge_kernel_error_response_scrubs_escapes_truncates_and_maps_code(
    rpc_code: protocol.ErrorCode,
    expected_beanie_code: str,
) -> None:
    """Kernel JSON-RPC error response is scrubbed, control-escaped, capped, and mapped by ErrorCode."""
    channel = _QueueChannel()
    secret = "s3cr3t-pass-word"
    scheme = "mongo" + "db"
    uri = f"{scheme}://reader:{secret}@db.example.invalid/app"
    scrubber = Scrubber([uri], password=secret)

    async def on_stop(reason: str) -> None:
        await asyncio.sleep(0)
        return None

    bridge = Bridge(channel, on_stop=on_stop, scrub=scrubber)
    channel.incoming.put_nowait(
        protocol.encode(protocol.ready()).rstrip(b"\n")
    )
    try:
        await bridge.start(timeout=2.0)

        run_task = asyncio.create_task(bridge.run("c1", "1 + 1", timeout=5.0))
        for _ in range(50):
            if channel.sent:
                break
            await asyncio.sleep(0.01)
        req = protocol.decode(channel.sent[0])
        assert req.id is not None

        raw_message = f"refused with {uri}\x1b[31m\nsecret={secret}: " + (
            "x" * (SESSION_ERROR_TEXT + 1000)
        )
        channel.incoming.put_nowait(
            protocol.encode(
                protocol.error_response(req.id, rpc_code, raw_message)
            ).rstrip(b"\n")
        )

        with pytest.raises(ContainerError) as exc_info:
            await run_task

        error = exc_info.value
        assert error.beanie_code == expected_beanie_code
        assert (
            error.beanie_hint
            == "Fix the code of the cell, or wait for the running cell "
            "to finish, and run it again."
        )
        text = str(error)
        assert "refused with" in text
        assert MASK in text
        assert secret not in text
        assert uri not in text
        assert "\x1b" not in text
        assert "\n" not in text
        assert r"\x1b" in text
        assert r"\n" in text
        assert len(text) <= SESSION_ERROR_TEXT
    finally:
        await bridge.close()


# -- Seccomp strict socket family allowlist and ptrace removal ----------------


def test_strict_seccomp_profile_allows_only_explicit_socket_families() -> None:
    """strict_profile allows only AF_UNIX/AF_INET/AF_INET6 and removes ptrace/process_vm_* and socketcall."""
    strict = json.loads(strict_profile())
    base = base_profile()
    assert strict != base

    expected_families = {
        int(socket.AF_UNIX),
        int(socket.AF_INET),
        int(socket.AF_INET6),
    }
    forbidden_families = {
        0,  # AF_UNSPEC
        16,  # AF_NETLINK
        17,  # AF_PACKET
        21,  # AF_RDS
        29,  # AF_CAN
        30,  # AF_TIPC
    }
    banned_syscalls = {
        "socketcall",
        "ptrace",
        "process_vm_readv",
        "process_vm_writev",
    }

    socket_families: set[int] = set()
    socketpair_families: set[int] = set()
    for rule in strict["syscalls"]:
        for banned in banned_syscalls:
            assert banned not in rule["names"]
        if "socket" in rule["names"]:
            assert rule["names"] == ["socket"]
            assert rule["action"] == "SCMP_ACT_ALLOW"
            args = rule.get("args") or []
            assert len(args) == 1
            assert args[0]["index"] == 0
            assert args[0]["op"] == "SCMP_CMP_EQ"
            socket_families.add(int(args[0]["value"]))
        if "socketpair" in rule["names"]:
            assert rule["names"] == ["socketpair"]
            assert rule["action"] == "SCMP_ACT_ALLOW"
            args = rule.get("args") or []
            assert len(args) == 1
            assert args[0]["index"] == 0
            assert args[0]["op"] == "SCMP_CMP_EQ"
            socketpair_families.add(int(args[0]["value"]))

    assert socket_families == expected_families
    assert socket_families.isdisjoint(forbidden_families)
    assert socketpair_families.issubset(expected_families)
    assert 30 not in socketpair_families
    for entry in strict["archMap"]:
        assert entry["subArchitectures"] == []


# -- DockerChannel._pump exit and read_line EOF on close with full queue ------


async def test_docker_channel_close_exits_pump_thread_when_queue_is_full() -> (
    None
):
    """DockerChannel.close() unblocks _pump when queue is full and read_line() returns None promptly."""
    left, right = socket.socketpair()
    loop = asyncio.get_running_loop()
    before_threads = set(threading.enumerate())
    channel = DockerChannel(left, loop)
    new_threads = [t for t in threading.enumerate() if t not in before_threads]
    assert len(new_threads) == 1
    pump_thread = new_threads[0]

    try:
        # Write more lines than QUEUE_SIZE without reading so _pump blocks in _put.
        payload = b"".join(
            f"line-{i}\n".encode() for i in range(QUEUE_SIZE + 4)
        )
        right.sendall(_frame(1, payload))

        for _ in range(50):
            if channel._queue.full():
                break
            await asyncio.sleep(0.02)
        assert channel._queue.full()
        # Give _pump a moment to block on the next _put call.
        await asyncio.sleep(0.05)

        await channel.close()
        pump_thread.join(timeout=1.5)
        assert not pump_thread.is_alive()

        # Draining queued items must reach None promptly instead of hanging forever.
        drained: list[bytes] = []
        for _ in range(QUEUE_SIZE + 2):
            item = await asyncio.wait_for(channel.read_line(), timeout=1.0)
            if item is None:
                break
            drained.append(item)
        else:
            pytest.fail("read_line() did not return None after close()")
        assert len(drained) <= QUEUE_SIZE
    finally:
        right.close()
        await channel.close()

    # Empty closed channel must also return None promptly from read_line().
    empty_left, empty_right = socket.socketpair()
    empty_channel = DockerChannel(empty_left, loop)
    try:
        await empty_channel.close()
        eof = await asyncio.wait_for(empty_channel.read_line(), timeout=1.0)
        assert eof is None
    finally:
        empty_right.close()
        await empty_channel.close()

    # Normal stdout line followed by remote EOF delivers line then None.
    norm_left, norm_right = socket.socketpair()
    norm_channel = DockerChannel(norm_left, loop)
    try:
        norm_right.sendall(_frame(1, b"hello\n"))
        norm_right.close()
        assert (
            await asyncio.wait_for(norm_channel.read_line(), timeout=1.0)
            == b"hello"
        )
        assert (
            await asyncio.wait_for(norm_channel.read_line(), timeout=1.0)
            is None
        )
        await norm_channel.close()
        assert norm_channel._put(b"after-close") is False
    finally:
        await norm_channel.close()

    # Oversized single line (no newline) when queue is full unblocks cleanly on close().
    big_left, big_right = socket.socketpair()
    big_channel = DockerChannel(big_left, loop)
    try:
        # Fill the queue first with QUEUE_SIZE short lines.
        big_right.sendall(
            _frame(1, b"".join(f"q-{i}\n".encode() for i in range(QUEUE_SIZE)))
        )
        for _ in range(50):
            if big_channel._queue.full():
                break
            await asyncio.sleep(0.02)
        assert big_channel._queue.full()
        # Send > LINE_LIMIT bytes with no newline so _pump hits the oversized-line _put.
        chunk = b"a" * 65536
        sent = 0
        while sent <= LINE_LIMIT:
            big_right.sendall(_frame(1, chunk))
            sent += len(chunk)
        await asyncio.sleep(0.05)
        await big_channel.close()
    finally:
        big_right.close()
        await big_channel.close()

    # Oversized single line on an open channel delivers the truncated prefix cleanly.
    trunc_left, trunc_right = socket.socketpair()
    trunc_channel = DockerChannel(trunc_left, loop)
    try:
        chunk = b"b" * 65536
        sent = 0
        while sent <= LINE_LIMIT:
            trunc_right.sendall(_frame(1, chunk))
            sent += len(chunk)
        trunc_right.sendall(_frame(1, b"\n"))
        trunc_right.close()
        got = await asyncio.wait_for(trunc_channel.read_line(), timeout=2.0)
        assert got is not None
        assert len(got) == LINE_LIMIT + 2
    finally:
        await trunc_channel.close()


# -- DockerExecutor real SDK exception types ----------------------------------


class _StubContainers:
    """Minimal containers facade raising caller-supplied exceptions."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def get(self, handle: str) -> Any:
        raise self._error

    def create(self, *args: Any, **kwargs: Any) -> Any:
        raise self._error


class _StubClient:
    """Minimal Docker client facade holding a containers facade."""

    def __init__(self, error: Exception) -> None:
        self.containers = _StubContainers(error)
        self.closed = False

    def close(self) -> None:
        self.closed = True


async def test_docker_executor_classifies_real_sdk_errors_not_class_names() -> (
    None
):
    """DockerExecutor classifies real docker.errors types instead of matching class name strings."""

    class NotFound(Exception):
        pass

    class ImageNotFound(Exception):
        pass

    class APIError(Exception):
        pass

    # Real docker.errors.NotFound on status() -> ContainerInfo(..., "gone").
    real_not_found_exec = DockerExecutor(
        client=_StubClient(docker.errors.NotFound("missing"))
    )
    try:
        info = await real_not_found_exec.status("c1")
        assert info.state == "gone"
        # Real docker.errors.NotFound on stop() -> succeeds quietly.
        await real_not_found_exec.stop("c1")
    finally:
        if hasattr(real_not_found_exec, "close"):
            await real_not_found_exec.close()

    # Decoy NotFound (not docker.errors.NotFound) must NOT be treated as gone on status() or stop().
    decoy_not_found_exec = DockerExecutor(client=_StubClient(NotFound("fake")))
    try:
        with pytest.raises(ContainerError) as exc_info:
            await decoy_not_found_exec.status("c1")
        assert exc_info.value.beanie_code == "engine"
        assert str(exc_info.value) == "the container engine cannot be reached"
        assert "socket exists" in (exc_info.value.beanie_hint or "")

        with pytest.raises(ContainerError) as stop_exc:
            await decoy_not_found_exec.stop("c1")
        assert stop_exc.value.beanie_code == "engine"
        assert str(stop_exc.value) == "the container engine cannot be reached"
        assert "socket exists" in (stop_exc.value.beanie_hint or "")
    finally:
        if hasattr(decoy_not_found_exec, "close"):
            await decoy_not_found_exec.close()

    # Real docker.errors.ImageNotFound (subclass of NotFound/APIError) -> missing image message & pull hint.
    real_image_exec = DockerExecutor(
        client=_StubClient(docker.errors.ImageNotFound("no such image"))
    )
    try:
        with pytest.raises(ContainerError) as exc_info:
            await real_image_exec.attach("c1")
        assert exc_info.value.beanie_code == "engine"
        assert (
            str(exc_info.value) == "the notebook image is not on this machine"
        )
        assert "docker pull" in (exc_info.value.beanie_hint or "")
    finally:
        if hasattr(real_image_exec, "close"):
            await real_image_exec.close()

    # Real docker.errors.NotFound (subclass of APIError) on attach() is an engine refusal, not unreachable.
    attach_exec = DockerExecutor(
        client=_StubClient(docker.errors.NotFound("gone"))
    )
    try:
        with pytest.raises(ContainerError) as exc_info:
            await attach_exec.attach("c1")
        assert exc_info.value.beanie_code == "engine"
        assert str(exc_info.value) == "the engine refused the container"
        assert (
            exc_info.value.beanie_hint
            == "Read the log of the container engine and check that it runs."
        )
    finally:
        if hasattr(attach_exec, "close"):
            await attach_exec.close()

    # Decoy ImageNotFound must NOT be misclassified as missing image.
    decoy_image_exec = DockerExecutor(
        client=_StubClient(ImageNotFound("fake"))
    )
    try:
        with pytest.raises(ContainerError) as exc_info:
            await decoy_image_exec.attach("c1")
        assert exc_info.value.beanie_code == "engine"
        assert str(exc_info.value) == "the container engine cannot be reached"
        assert "socket exists" in (exc_info.value.beanie_hint or "")
    finally:
        if hasattr(decoy_image_exec, "close"):
            await decoy_image_exec.close()

    # Decoy APIError must NOT be misclassified as engine refusal.
    decoy_api_exec = DockerExecutor(client=_StubClient(APIError("fake")))
    try:
        with pytest.raises(ContainerError) as exc_info:
            await decoy_api_exec.attach("c1")
        assert exc_info.value.beanie_code == "engine"
        assert str(exc_info.value) == "the container engine cannot be reached"
        assert "socket exists" in (exc_info.value.beanie_hint or "")
    finally:
        if hasattr(decoy_api_exec, "close"):
            await decoy_api_exec.close()


# -- Oversized frame raises ContainerError and propagates through DockerChannel


async def test_read_frames_and_docker_channel_raise_container_error_on_oversized_frame() -> (
    None
):
    """Oversized attach frames raise ContainerError (with concrete hint) in read_frames and DockerChannel."""
    # Direct read_frames check: must raise ContainerError (BeanieError), not raw OverflowError.
    left1, right1 = socket.socketpair()
    try:
        right1.sendall(struct.pack(">BxxxL", 1, 64))
        with pytest.raises(ContainerError) as exc_info:
            list(read_frames(left1, cap=16))
        error = exc_info.value
        assert isinstance(error, BeanieError)
        assert error.beanie_code == "protocol"
        assert "frame" in str(error).lower()
        assert "cap" in str(error).lower()
        assert "restart" in (error.beanie_hint or "").lower()
    finally:
        left1.close()
        right1.close()

    # DockerChannel check: _pump must propagate the frame-cap error instead of swallowing it as EOF.
    left2, right2 = socket.socketpair()
    loop = asyncio.get_running_loop()
    channel = DockerChannel(left2, loop)
    try:
        right2.sendall(struct.pack(">BxxxL", 1, FRAME_CAP + 1))
        with pytest.raises(ContainerError) as exc_info:
            await asyncio.wait_for(channel.read_line(), timeout=2.0)
        error = exc_info.value
        assert error.beanie_code == "protocol"
        assert "frame" in str(error).lower()
        assert "cap" in str(error).lower()
        assert "restart" in (error.beanie_hint or "").lower()
    finally:
        right2.close()
        await channel.close()


# -- Clean shutdown of thread pools and Docker client -------------------------


class _FailingCloseClient(_StubClient):
    """Stub client whose close() raises to verify warning logging and pool shutdown."""

    def close(self) -> None:
        raise RuntimeError("socket already gone")


async def test_docker_executor_and_channel_close_owned_thread_pools(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """DockerExecutor.close() shuts down pools and client (idempotently); DockerChannel closes owned pool only."""
    stub_client = _StubClient(RuntimeError("unused"))
    executor = DockerExecutor(client=stub_client)
    assert hasattr(executor, "close")
    await executor.close()
    assert stub_client.closed is True
    # Repeat close() must be idempotent.
    await executor.close()

    with pytest.raises(RuntimeError):
        executor._calls.submit(lambda: None)
    with pytest.raises(RuntimeError):
        executor._pipes.submit(lambda: None)

    # Failing client.close() logs a warning and still shuts down both thread pools.
    failing_executor = DockerExecutor(
        client=_FailingCloseClient(RuntimeError("unused"))
    )
    with caplog.at_level("WARNING"):
        await failing_executor.close()
    assert any(
        "container engine client close failed" in r.message
        for r in caplog.records
    )
    with pytest.raises(RuntimeError):
        failing_executor._calls.submit(lambda: None)
    with pytest.raises(RuntimeError):
        failing_executor._pipes.submit(lambda: None)

    # DockerExecutor with client=None closes cleanly without touching Docker.
    unopened_executor = DockerExecutor(client=None)
    await unopened_executor.close()
    with pytest.raises(RuntimeError):
        unopened_executor._calls.submit(lambda: None)
    with pytest.raises(RuntimeError):
        unopened_executor._pipes.submit(lambda: None)

    # DockerChannel with owned pool (pool=None) shuts down its pool on close().
    left1, right1 = socket.socketpair()
    loop = asyncio.get_running_loop()
    owned_channel = DockerChannel(left1, loop, pool=None)
    try:
        await owned_channel.close()
        with pytest.raises(RuntimeError):
            owned_channel._pool.submit(lambda: None)
    finally:
        right1.close()

    # DockerChannel with shared external pool leaves the external pool open on close().
    shared_pool = ThreadPoolExecutor(1, "test-shared-pipe")
    left2, right2 = socket.socketpair()
    shared_channel = DockerChannel(left2, loop, pool=shared_pool)
    try:
        await shared_channel.close()
        assert shared_pool.submit(lambda: 42).result(timeout=1.0) == 42
    finally:
        right2.close()
        shared_pool.shutdown(wait=True)
