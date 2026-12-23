"""Feature tests for the folded notebook kernel package, supervisor handshake,
version equality check, error hierarchy, and admin-free imports."""

from __future__ import annotations

import asyncio
import io
import json
import socket
import subprocess
import sys
from typing import Any

import pytest

import beanie
from beanie.exceptions import (
    BeanieError,
    ContainerError,
    MissingLibraryError,
    NotebookError,
    OwnImageError,
    ProtocolError,
    WorkerStuckError,
)
from beanie.notebook._container.bridge import Bridge
from beanie.notebook._container.executor import Channel
from beanie.notebook._kernel import protocol, supervisor, worker
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = pytest.mark.feature


class MemoryChannel(Channel):
    """In-memory bidirectional line channel for driving `Bridge`."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.outgoing: list[bytes] = []

    def feed(self, message: dict[str, object]) -> None:
        self.incoming.put_nowait(protocol.encode(message).rstrip(b"\n"))

    async def read_line(self) -> bytes | None:
        return await self.incoming.get()

    async def write_line(self, line: bytes) -> None:
        self.outgoing.append(line)

    async def close(self) -> None:
        self.incoming.put_nowait(None)


def test_ready_message_carries_beanie_version_without_protocol_or_accepts() -> (
    None
):
    message = protocol.ready()
    assert message["method"] == protocol.Method.READY
    assert message["params"] == {"version": beanie.__version__}
    assert "protocol" not in message["params"]
    assert "accepts" not in message["params"]
    assert not hasattr(protocol, "PROTOCOL_VERSION")
    assert not hasattr(protocol, "version_of")


async def test_bridge_accepts_matching_beanie_version_and_sends_limits_and_rights() -> (
    None
):
    channel = MemoryChannel()
    stopped: list[str] = []

    async def on_stop(reason: str) -> None:
        await asyncio.sleep(0)
        stopped.append(reason)

    bridge = Bridge(channel, on_stop=on_stop)
    channel.feed(protocol.ready())
    await bridge.start(timeout=5.0)

    await bridge.set_limits({"max_text": 100})
    await bridge.set_rights('{"collections": []}')
    await bridge.close()

    sent = {
        msg.method: msg.params
        for line in channel.outgoing
        for msg in (protocol.decode(line),)
    }
    assert sent[protocol.Method.SESSION_LIMITS] == {
        "limits": {"max_text": 100}
    }
    assert sent[protocol.Method.SESSION_RIGHTS] == {
        "rights": '{"collections": []}'
    }
    assert stopped == []


@pytest.mark.parametrize(
    "bad_params",
    [
        {"version": "0.0.0-mismatch"},
        {},
        {"version": 1},
    ],
)
async def test_bridge_refuses_mismatched_or_missing_beanie_version_with_hint(
    bad_params: dict[str, object],
) -> None:
    channel = MemoryChannel()

    async def on_stop(reason: str) -> None:
        await asyncio.sleep(0)

    bridge = Bridge(channel, on_stop=on_stop)
    channel.feed(protocol.notification(protocol.Method.READY, bad_params))

    with pytest.raises(ContainerError) as exc_info:
        await bridge.start(timeout=5.0)
    await bridge.close()

    assert exc_info.value.beanie_code == "protocol"
    assert beanie.__version__ in (exc_info.value.beanie_hint or "")
    assert "Rebuild the image" in (exc_info.value.beanie_hint or "")


def test_supervisor_subprocess_emits_ready_with_beanie_version() -> None:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    with subprocess.Popen(
        [sys.executable, "-m", "beanie.notebook._kernel.supervisor"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    ) as proc:
        assert proc.stdin is not None
        assert proc.stdout is not None
        try:
            line = proc.stdout.readline()
            assert line, (
                proc.stderr.read().decode("utf-8", "replace")
                if proc.stderr
                else ""
            )
            message = json.loads(line.decode("utf-8"))
            assert message["method"] == "ready"
            assert message["params"] == {"version": beanie.__version__}
            proc.stdin.write(
                protocol.encode(
                    protocol.notification(protocol.Method.SESSION_EXIT)
                )
            )
            proc.stdin.flush()
            proc.wait(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_kernel_modules_import_without_beanie_admin_or_web_stack() -> None:
    blocked = (
        "beanie.platform.admin",
        "fastapi",
        "jinja2",
        "starlette",
        "uvicorn",
    )
    modules = (
        "beanie.notebook",
        "beanie.notebook._kernel",
        "beanie.notebook._kernel.protocol",
        "beanie.notebook._kernel.supervisor",
        "beanie.notebook._kernel.worker",
        "beanie.notebook._kernel.cell",
        "beanie.notebook._kernel.values",
        "beanie.notebook._kernel.chart",
        "beanie.notebook._kernel.scrub",
        "beanie.notebook._kernel.output_buffer",
    )
    code = (
        "import importlib, sys\n"
        f"for name in {blocked!r}:\n"
        "    sys.modules[name] = None\n"
        f"for mod in {modules!r}:\n"
        "    importlib.import_module(mod)\n"
        "print('ok')\n"
    )
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "ok"


@pytest.mark.parametrize(
    "error_cls",
    [ProtocolError, WorkerStuckError, OwnImageError, MissingLibraryError],
)
def test_kernel_errors_inherit_beanie_notebook_error_with_hint(
    error_cls: type[NotebookError],
) -> None:
    assert issubclass(error_cls, NotebookError)
    assert issubclass(error_cls, BeanieError)
    err = error_cls("broken", hint="Retry after rebuilding.")
    assert err.beanie_hint == "Retry after rebuilding."


def test_protocol_limits_fit_checks_types_names_and_bounds() -> None:
    assert protocol.limits_fit({"max_text": 100}) is True
    assert protocol.limits_fit({}) is False
    assert protocol.limits_fit("not-a-dict") is False
    assert protocol.limits_fit({"max_points": 10}) is False
    assert protocol.limits_fit({"max_text": True}) is False
    assert protocol.limits_fit({"max_text": "100"}) is False
    assert protocol.limits_fit({"max_text": 0}) is False
    assert protocol.limits_fit({"max_text": 10_000_000}) is False


def test_protocol_encode_decode_checks_and_rate_limit_errors_carry_hints() -> (
    None
):
    with pytest.raises(ProtocolError, match="cannot be encoded") as enc_err:
        protocol.encode({"bad": object()})
    assert enc_err.value.beanie_hint

    with pytest.raises(ProtocolError, match="size limit") as enc_size:
        protocol.encode({"text": "x" * 200}, limit=50)
    assert enc_size.value.beanie_hint

    bad_lines: list[tuple[bytes, str]] = [
        (b"x" * 60, "size limit"),
        (b'{"a": 1}\n{"b": 2}', "raw newline"),
        (b"", "empty line"),
        (b"\xff\xfe", "UTF-8"),
        (b"{not-json", "not JSON"),
        (b'{"x": NaN}', "NaN is not valid JSON"),
        (b"[" * 100_000 + b"]" * 100_000, "nested too deeply"),
        (b"[]", "JSON object"),
        (b'{"jsonrpc": "1.0"}', '"jsonrpc": "2.0"'),
        (b'{"jsonrpc": "2.0", "method": 1}', "method must be a string"),
        (b'{"jsonrpc": "2.0", "method": "x", "id": true}', "id must be"),
        (b'{"jsonrpc": "2.0", "method": "x", "params": []}', "params must be"),
        (b'{"jsonrpc": "2.0"}', "needs a method or an id"),
        (
            b'{"jsonrpc": "2.0", "id": 1, "result": 1, "error": {"code": 1, "message": "x"}}',
            "not both",
        ),
        (
            b'{"jsonrpc": "2.0", "id": 1, "error": {"code": true, "message": "x"}}',
            "integer code",
        ),
    ]
    for raw, pattern in bad_lines:
        with pytest.raises(ProtocolError, match=pattern) as exc_info:
            protocol.decode(
                raw, limit=50 if pattern == "size limit" else 300_000
            )
        assert exc_info.value.beanie_hint

    with pytest.raises(ProtocolError, match="kernel may not send") as from_err:
        protocol.check_from_kernel(
            protocol.Message("request", 1, protocol.Method.CELL_RUN)
        )
    assert from_err.value.beanie_hint

    with pytest.raises(ProtocolError, match="runner may not send") as to_err:
        protocol.check_to_kernel(
            protocol.Message("notification", None, protocol.Method.READY)
        )
    assert to_err.value.beanie_hint

    limiter = protocol.RateLimit(1, clock=lambda: 10.0)
    limiter.hit()
    with pytest.raises(ProtocolError, match="rate limit") as rate_err:
        limiter.hit()
    assert rate_err.value.beanie_hint


def test_bridge_kernel_of_refuses_non_string_name() -> None:
    with pytest.raises(ProtocolError, match="named by a text") as exc_info:
        Bridge._kernel_of({"kernel": 123})
    assert exc_info.value.beanie_hint


def test_supervisor_send_all_timeout_and_cli_help_and_runner_validation() -> (
    None
):
    sock_a, sock_b = socket.socketpair()
    try:
        sock_a.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        sock_b.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        with pytest.raises(WorkerStuckError, match="did not read") as stuck:
            supervisor.send_all(sock_a, b"x" * (4 * 1024 * 1024), 0.01)
        assert stuck.value.beanie_hint
    finally:
        sock_a.close()
        sock_b.close()

    sup = supervisor.Supervisor(io.BytesIO(), io.BytesIO())
    with pytest.raises(ProtocolError, match="short uri") as login_err:
        sup.take_login(
            protocol.Message(
                "notification",
                None,
                protocol.Method.SESSION_LOGIN,
                {"uri": ""},
            )
        )
    assert login_err.value.beanie_hint
    with pytest.raises(ProtocolError, match="needs an id") as run_err:
        sup.on_cell_run(
            protocol.Message("request", None, protocol.Method.CELL_RUN, {})
        )
    assert run_err.value.beanie_hint

    with pytest.raises(SystemExit) as sup_help:
        supervisor.main(["--help"])
    assert sup_help.value.code == 0

    with pytest.raises(SystemExit) as wrk_help:
        worker.main(["--help"])
    assert wrk_help.value.code == 0


async def test_worker_serve_applies_limits_and_real_classes_refuses_missing_module() -> (
    None
):
    with pytest.raises(OwnImageError) as img_err:
        worker.real_classes("no_such_beanie_notebook_mod", "{}")
    assert img_err.value.beanie_hint

    parent, child = socket.socketpair()
    try:
        task = asyncio.create_task(worker.serve(child))
        with parent.makefile("rb") as reader:
            ready_line = await asyncio.to_thread(reader.readline)
            ready_msg = json.loads(ready_line.decode("utf-8"))
            assert ready_msg["params"] == {"version": beanie.__version__}
            parent.sendall(
                protocol.encode(
                    protocol.notification(
                        protocol.Method.SESSION_LIMITS,
                        {"limits": {"max_text": 500}},
                    )
                )
            )
            parent.sendall(
                protocol.encode(
                    protocol.notification(protocol.Method.SESSION_EXIT)
                )
            )
        await asyncio.wait_for(task, timeout=10.0)
    finally:
        parent.close()
        child.close()


def test_supervisor_hand_to_kernels_and_run_handle_worker_stuck_error() -> (
    None
):
    class ReadyWorkerStub:
        ready = True

        def __init__(self) -> None:
            self.killed = False

        def kill(self) -> None:
            self.killed = True

    sock_a, sock_b = socket.socketpair()
    try:
        sock_a.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        sock_b.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)

        # 1. Cover Supervisor.hand_to_kernels `except WorkerStuckError:`
        out_broadcast = io.BytesIO()
        sup_broadcast = supervisor.Supervisor(io.BytesIO(), out_broadcast)
        stub = ReadyWorkerStub()
        state: Any = sup_broadcast.ensure(supervisor.MAIN)
        sup_broadcast.choose(supervisor.MAIN)
        state.worker = stub
        sup_broadcast.hand_to_kernels(
            lambda _w: supervisor.send_all(
                sock_a, b"x" * (4 * 1024 * 1024), 0.01
            )
        )
        sup_broadcast.writer.close()
        assert stub.killed is True
        assert state.worker is None

        # 2. Cover Supervisor.run `except WorkerStuckError:`
        run_stub = ReadyWorkerStub()

        class StuckRunSupervisor(supervisor.Supervisor):
            def __init__(self, out: io.BytesIO) -> None:
                super().__init__(io.BytesIO(), out)
                self.calls = 0

            def spawn(self) -> None:
                st: Any = self.ensure(supervisor.MAIN)
                self.choose(supervisor.MAIN)
                st.worker = run_stub
                self.events.put(supervisor.Tick())
                self.events.put(supervisor.Tick())

            def handle(self, event: object) -> int | None:
                self.calls += 1
                if self.calls == 1:
                    supervisor.send_all(sock_a, b"x" * (4 * 1024 * 1024), 0.01)
                return 0

            def shutdown(self) -> None:
                self.writer.close()

        out_run = io.BytesIO()
        sup_run = StuckRunSupervisor(out_run)
        assert sup_run.run() == 0
        assert sup_run.calls == 2
        assert run_stub.killed is True
        assert sup_run.worker is None
    finally:
        sock_a.close()
        sock_b.close()
