"""Feature tests for notebook kernel supervisor reliability, isolation, and protocol validation."""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from beanie.notebook._kernel import protocol, supervisor
from tests.support.process import REPOSITORY, environment_without_coverage

pytestmark = pytest.mark.feature


class _StubProc:
    """Minimal process handle for in-process supervisor routing tests."""

    stdout: Any = None
    stderr: Any = None
    pid: int = -1


class _StubWorker:
    """In-process worker double recording messages sent by the supervisor."""

    def __init__(self, *, ready: bool = True) -> None:
        self.ready = ready
        self.proc = _StubProc()
        self.sent: list[dict[str, Any]] = []
        self.killed = False

    def send(self, message: dict[str, Any], limit: int) -> None:
        protocol.encode(message, limit)
        self.sent.append(message)

    def kill(self) -> int | None:
        self.killed = True
        return None


def _decode_lines(buf: io.BytesIO) -> list[protocol.Message]:
    return [
        protocol.decode(line)
        for line in buf.getvalue().splitlines()
        if line.strip()
    ]


def test_writer_does_not_hang_when_runner_pipe_is_broken() -> None:
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    out = os.fdopen(write_fd, "wb", buffering=0)
    writer = supervisor.Writer(out)

    errors: list[BaseException] = []

    def flood_and_close() -> None:
        try:
            for index in range(supervisor.QUEUE_SIZE * 2 + 5):
                writer.send(
                    protocol.notification(
                        protocol.Method.LOG,
                        {"level": "info", "text": f"message {index}"},
                    ),
                    protocol.MAX_MESSAGE,
                )
            writer.close()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=flood_and_close, daemon=True)
    thread.start()
    try:
        thread.join(timeout=2.0)
        assert not thread.is_alive(), (
            "Writer.send/close hung after the runner pipe broke"
        )
        assert errors == [], (
            f"Writer raised unexpected exception on broken pipe: {errors!r}"
        )
    finally:
        out.close()


def test_from_outside_treats_exited_nonzero_sender_pid_as_internal() -> None:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_pid = proc.pid
    proc.wait(timeout=10)

    live_child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"]
    )
    try:
        assert supervisor.from_outside(0) is True
        assert supervisor.from_outside(os.getppid()) is True
        assert supervisor.from_outside(live_child.pid) is False
        assert supervisor.from_outside(dead_pid) is False
    finally:
        live_child.kill()
        live_child.wait(timeout=5)


def test_worker_ignores_shadowing_stdlib_module_in_working_directory(
    tmp_path: Path,
) -> None:
    (tmp_path / "ast.py").write_text(
        'raise RuntimeError("shadowed stdlib ast")\n', encoding="utf-8"
    )
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    with subprocess.Popen(
        [
            sys.executable,
            "-P",
            "-m",
            "beanie.notebook._kernel.supervisor",
            "--start-timeout",
            "4",
        ],
        cwd=tmp_path,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    ) as proc:
        assert proc.stdin is not None
        assert proc.stdout is not None
        try:
            ready_line: list[bytes] = []

            def read_ready() -> None:
                assert proc.stdout is not None
                ready_line.append(proc.stdout.readline())

            reader = threading.Thread(target=read_ready, daemon=True)
            reader.start()
            reader.join(timeout=5.0)
            assert ready_line, (
                "supervisor did not emit ready when cwd contained shadowing ast.py"
            )
            assert ready_line[0], (
                "supervisor closed stdout before ready when cwd contained shadowing ast.py"
            )
            ready_msg = json.loads(ready_line[0].decode("utf-8"))
            assert ready_msg["method"] == protocol.Method.READY

            proc.stdin.write(
                protocol.encode(
                    protocol.request(
                        1,
                        protocol.Method.CELL_RUN,
                        {
                            "id": "iso-check",
                            "code": "import sys\nsys.flags.isolated",
                        },
                    )
                )
            )
            proc.stdin.flush()

            messages: list[dict[str, Any]] = []
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                line = proc.stdout.readline()
                if not line:
                    break
                msg = json.loads(line.decode("utf-8"))
                messages.append(msg)
                if msg.get("method") == protocol.Method.CELL_DONE:
                    break

            done = next(
                (
                    m
                    for m in messages
                    if m.get("method") == protocol.Method.CELL_DONE
                ),
                None,
            )
            assert done is not None, f"missing cell.done in {messages!r}"
            assert done["params"]["status"] == protocol.CellStatus.OK
            rendered = " ".join(
                str(item.get("text", ""))
                for item in done["params"]["outputs"]
                if isinstance(item, dict)
            )
            assert "1" in rendered, (
                f"expected isolated flag 1, got {done['params']!r}"
            )

            proc.stdin.write(
                protocol.encode(
                    protocol.notification(protocol.Method.SESSION_EXIT)
                )
            )
            proc.stdin.flush()
            proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


@pytest.mark.parametrize(
    "bad_params",
    [
        {"id": "c1", "status": "ok", "outputs": 5, "error": None},
        {"id": "c1", "status": "ok", "outputs": "not-a-list", "error": None},
        {"id": "c1", "status": "ok", "outputs": ["not-a-dict"], "error": None},
        {
            "id": "c1",
            "status": "ok",
            "outputs": {"type": "text"},
            "error": None,
        },
        {"id": "c1", "status": "bogus", "outputs": [], "error": None},
        {"id": "c1", "status": "ok", "outputs": [], "error": 123},
    ],
)
def test_malformed_worker_cell_done_drops_worker_instead_of_crashing_supervisor(
    bad_params: dict[str, Any],
) -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(
        io.BytesIO(), out, supervisor.Settings(max_message=4096)
    )
    stub = _StubWorker(ready=True)
    state: Any = sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    state.worker = stub
    sup.cell = "c1"
    sup.cell_request = 1
    sup.cell_answered = True

    sup.on_worker(
        protocol.encode(
            protocol.notification(protocol.Method.CELL_DONE, bad_params)
        )
    )
    sup.writer.close()

    assert stub.killed is True
    assert sup.worker is None
    assert sup.cell is None
    messages = _decode_lines(out)
    assert any(
        m.method == protocol.Method.LOG
        and "broke the protocol" in str(m.params.get("text", ""))
        for m in messages
    )
    done = [m for m in messages if m.method == protocol.Method.CELL_DONE]
    assert len(done) == 1
    assert done[0].params["status"] == protocol.CellStatus.KILLED


def test_cell_cancel_while_waiting_for_worker_ready_cancels_without_running() -> (
    None
):
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    stub = _StubWorker(ready=False)
    state: Any = sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    state.worker = stub

    sup.on_runner(
        protocol.encode(
            protocol.request(
                7,
                protocol.Method.CELL_RUN,
                {"id": "c-wait", "code": "value = 42"},
            )
        )
    )
    assert sup.waiting_run is not None

    sup.on_runner(
        protocol.encode(protocol.notification(protocol.Method.CELL_CANCEL, {}))
    )

    assert sup.waiting_run is None
    assert sup.cell is None
    assert sup.cancel_at is None
    assert stub.sent == []
    assert stub.killed is False

    sup.on_worker(protocol.encode(protocol.ready()))
    sup.writer.close()

    assert not any(
        m.get("method") == protocol.Method.CELL_RUN for m in stub.sent
    )

    messages = _decode_lines(out)
    responses = [m for m in messages if m.kind == "response" and m.id == 7]
    assert len(responses) == 1
    assert responses[0].result == {"started": True}
    done = [m for m in messages if m.method == protocol.Method.CELL_DONE]
    assert len(done) == 1
    assert done[0].params["id"] == "c-wait"
    assert done[0].params["status"] == protocol.CellStatus.STOPPED
    assert done[0].params["error"] is None


def test_worker_closing_socket_while_alive_does_not_report_oom() -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    sup.spawn()
    worker = sup.worker
    assert worker is not None
    try:
        assert worker.proc.poll() is None
        sup.cell = "c-live"
        sup.cell_request = 1
        sup.cell_answered = True

        sup.handle(supervisor.WorkerEnd(worker))
        sup.writer.close()
    finally:
        if worker.proc.poll() is None:
            worker.kill()
        for handle in (worker._file, worker.proc.stdout, worker.proc.stderr):
            if handle is not None:
                handle.close()

    messages = _decode_lines(out)
    done = [m for m in messages if m.method == protocol.Method.CELL_DONE]
    assert len(done) == 1
    assert done[0].params["status"] == protocol.CellStatus.KILLED
    note = done[0].params["outputs"][-1]["text"]
    assert "memory" not in note.lower(), f"unexpected OOM note: {note!r}"


def test_worker_killed_externally_with_sigkill_reports_memory_note() -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    sup.spawn()
    worker = sup.worker
    assert worker is not None
    try:
        os.kill(worker.proc.pid, signal.SIGKILL)
        worker.proc.wait(timeout=5)
        sup.cell = "c-oom"
        sup.cell_request = 1
        sup.cell_answered = True

        sup.handle(supervisor.WorkerEnd(worker))
        sup.writer.close()
    finally:
        if worker.proc.poll() is None:
            worker.kill()
        for handle in (worker._file, worker.proc.stdout, worker.proc.stderr):
            if handle is not None:
                handle.close()

    messages = _decode_lines(out)
    done = [m for m in messages if m.method == protocol.Method.CELL_DONE]
    assert len(done) == 1
    note = done[0].params["outputs"][-1]["text"]
    assert "more memory than allowed" in note


@pytest.mark.parametrize("request_id", ["", 0])
def test_cell_run_preserves_empty_string_and_zero_request_ids(
    request_id: int | str,
) -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    stub = _StubWorker(ready=True)
    state: Any = sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    state.worker = stub

    sup.on_runner(
        protocol.encode(
            protocol.request(
                request_id,
                protocol.Method.CELL_RUN,
                {"id": "c-id", "code": "1 + 1"},
            )
        )
    )
    assert len(stub.sent) == 1
    assert stub.sent[0]["id"] == request_id
    assert type(stub.sent[0]["id"]) is type(request_id)

    sup.on_worker(
        protocol.encode(protocol.response(request_id, {"started": True}))
    )
    sup.writer.close()

    assert stub.killed is False
    messages = _decode_lines(out)
    responses = [m for m in messages if m.kind == "response"]
    assert len(responses) == 1
    assert responses[0].id == request_id
    assert type(responses[0].id) is type(request_id)


@pytest.mark.parametrize("bad_code", [5, ["print(1)"], {"a": 1}, True, None])
def test_cell_run_rejects_non_string_code_with_invalid_params(
    bad_code: Any,
) -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    stub = _StubWorker(ready=True)
    state: Any = sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    state.worker = stub

    sup.on_runner(
        protocol.encode(
            protocol.request(
                11,
                protocol.Method.CELL_RUN,
                {"id": "c-bad-code", "code": bad_code},
            )
        )
    )
    sup.writer.close()

    assert sup.cell is None
    assert stub.sent == []
    messages = _decode_lines(out)
    errors = [m for m in messages if m.kind == "error" and m.id == 11]
    assert len(errors) == 1
    assert errors[0].error is not None
    assert errors[0].error["code"] == protocol.ErrorCode.INVALID_PARAMS
    message = errors[0].error["message"].lower()
    assert "code" in message
    assert "string" in message


def test_output_buffer_decodes_multibyte_utf8_split_across_chunks() -> None:
    from beanie.notebook._kernel.output_buffer import OutputBuffer

    forwarded: list[dict[str, Any]] = []
    buf = OutputBuffer(lambda: "c-utf8", forwarded.append)
    buf.begin(4096)
    raw = "жук".encode()
    buf.on_raw("stdout", raw[:3])
    buf.on_raw("stdout", raw[3:])
    buf.drain_held()

    assert len(buf.items) == 1
    assert buf.items[0]["text"] == "жук"


def test_protocol_check_cell_done_and_fit_done_handle_valid_and_edge_shapes() -> (
    None
):
    protocol.check_cell_done(
        {
            "id": "c1",
            "status": protocol.CellStatus.OK,
            "outputs": [{"type": "text", "text": "hello"}],
            "error": None,
        }
    )
    protocol.check_cell_done(
        {
            "id": "c1",
            "status": protocol.CellStatus.ERROR,
            "outputs": None,
            "error": {"type": "ValueError", "message": "bad", "trace": ""},
        }
    )
    fitted = protocol.fit_done(
        {
            "id": "c1",
            "status": protocol.CellStatus.OK,
            "outputs": ["non-dict-item" * 20],
            "error": None,
        },
        limit=120,
    )
    assert fitted["outputs"] == [{"type": "text", "text": protocol.TOO_BIG}]

    truncated = protocol.fit_done(
        {
            "id": "c1",
            "status": protocol.CellStatus.OK,
            "outputs": [{"type": "text", "text": "a" * 300}],
            "error": None,
        },
        limit=260,
    )
    assert len(truncated["outputs"]) == 2
    assert truncated["outputs"][0]["type"] == "text"
    assert truncated["outputs"][0]["text"].startswith("a")
    assert len(truncated["outputs"][0]["text"]) < 300
    assert truncated["outputs"][1] == {
        "type": "text",
        "text": protocol.TOO_BIG,
    }


def test_cell_cancel_forwards_to_running_worker_and_ignores_idle_kernel() -> (
    None
):
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    stub = _StubWorker(ready=True)
    state: Any = sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    state.worker = stub

    # Idle kernel (no running cell, no waiting_run): cancel is a no-op.
    sup.on_runner(
        protocol.encode(protocol.notification(protocol.Method.CELL_CANCEL, {}))
    )
    assert stub.sent == []
    assert sup.cancel_at is None

    # Running cell (waiting_run is None): cancel is forwarded to the worker.
    sup.cell = "c-running"
    sup.on_runner(
        protocol.encode(protocol.notification(protocol.Method.CELL_CANCEL, {}))
    )
    sup.writer.close()

    assert len(stub.sent) == 1
    assert stub.sent[0]["method"] == protocol.Method.CELL_CANCEL
    assert sup.cancel_at is not None


def test_waiting_run_is_forwarded_when_worker_becomes_ready() -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    stub = _StubWorker(ready=False)
    state: Any = sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    state.worker = stub

    sup.on_runner(
        protocol.encode(
            protocol.request(
                21,
                protocol.Method.CELL_RUN,
                {"id": "c-queued", "code": "2 + 2"},
            )
        )
    )
    assert sup.waiting_run is not None
    assert stub.sent == []

    sup.on_worker(protocol.encode(protocol.ready()))
    sup.writer.close()

    assert sup.waiting_run is None
    assert len(stub.sent) == 1
    assert stub.sent[0]["method"] == protocol.Method.CELL_RUN
    assert stub.sent[0]["id"] == 21


def test_worker_kill_uses_reaped_exit_code_when_already_reaped() -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    sup.spawn()
    worker = sup.worker
    assert worker is not None
    try:
        os.kill(worker.proc.pid, signal.SIGKILL)
        deadline = time.monotonic() + 5.0
        while worker.exit_code is None and time.monotonic() < deadline:
            sup.reap()
            time.sleep(0.01)
        assert worker.exit_code == -9
        sup.cell = "c-reaped"
        sup.cell_request = 1
        sup.cell_answered = True

        sup.handle(supervisor.WorkerEnd(worker))
        sup.writer.close()
    finally:
        if worker.proc.poll() is None:
            worker.kill()
        for handle in (worker._file, worker.proc.stdout, worker.proc.stderr):
            if handle is not None:
                handle.close()

    messages = _decode_lines(out)
    done = [m for m in messages if m.method == protocol.Method.CELL_DONE]
    assert len(done) == 1
    note = done[0].params["outputs"][-1]["text"]
    assert "more memory than allowed" in note


def test_unexpected_exception_in_worker_handler_drops_worker_and_keeps_supervisor_alive() -> (
    None
):
    class _ExplodingRouteSupervisor(supervisor.Supervisor):
        def route(
            self, worker: supervisor.Worker, message: protocol.Message
        ) -> None:
            raise TypeError("unexpected worker shape bug")

    out = io.BytesIO()
    sup = _ExplodingRouteSupervisor(io.BytesIO(), out)
    stub = _StubWorker(ready=True)
    state: Any = sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    state.worker = stub
    sup.cell = "c-boom"
    sup.cell_request = 1
    sup.cell_answered = True

    sup.on_worker(protocol.encode(protocol.ready()))
    sup.writer.close()

    assert stub.killed is True
    assert sup.worker is None
    assert sup.cell is None
    messages = _decode_lines(out)
    assert any(
        m.method == protocol.Method.LOG
        and "unexpected error" in str(m.params.get("text", ""))
        for m in messages
    )
    done = [m for m in messages if m.method == protocol.Method.CELL_DONE]
    assert len(done) == 1
    assert done[0].params["status"] == protocol.CellStatus.KILLED


def test_forward_run_rejects_missing_request_id_with_protocol_error() -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    stub = _StubWorker(ready=True)
    state: Any = sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    state.worker = stub
    try:
        with pytest.raises(protocol.ProtocolError, match="needs an id") as exc:
            sup.forward_run(
                protocol.Message("request", None, protocol.Method.CELL_RUN, {})
            )
        assert exc.value.beanie_hint
    finally:
        sup.writer.close()


def _spawn_supervisor_process(
    cwd: Path, *, cancel_grace: float = 0.2
) -> subprocess.Popen[bytes]:
    env = environment_without_coverage()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
    )
    return subprocess.Popen(
        [
            sys.executable,
            "-P",
            "-m",
            "beanie.notebook._kernel.supervisor",
            "--start-timeout",
            "10",
            "--cancel-grace",
            str(cancel_grace),
        ],
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def _read_until_method(
    proc: subprocess.Popen[bytes], method: str, timeout: float = 10.0
) -> dict[str, Any]:
    assert proc.stdout is not None
    found: list[dict[str, Any]] = []

    def reader() -> None:
        assert proc.stdout is not None
        while True:
            line = proc.stdout.readline()
            if not line:
                return
            msg = json.loads(line.decode("utf-8"))
            if msg.get("method") == method:
                found.append(msg)
                return

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    assert found, f"did not receive {method!r} within {timeout}s"
    return found[0]


def test_supervisor_ignores_sigterm_and_sigint_from_worker_cell(
    tmp_path: Path,
) -> None:
    """A cell sending SIGTERM/SIGINT to its supervisor does not end the supervisor."""
    with _spawn_supervisor_process(tmp_path) as proc:
        assert proc.stdin is not None
        try:
            ready = _read_until_method(proc, protocol.Method.READY)
            assert ready["method"] == protocol.Method.READY

            proc.stdin.write(
                protocol.encode(
                    protocol.request(
                        1,
                        protocol.Method.CELL_RUN,
                        {
                            "id": "sig-probe",
                            "code": (
                                "import os, signal, time\n"
                                "os.kill(os.getppid(), signal.SIGTERM)\n"
                                "os.kill(os.getppid(), signal.SIGINT)\n"
                                "time.sleep(0.1)\n"
                                "'survived'\n"
                            ),
                        },
                    )
                )
            )
            proc.stdin.flush()

            done = _read_until_method(proc, protocol.Method.CELL_DONE)
            assert done["params"]["status"] == protocol.CellStatus.OK
            rendered = " ".join(
                str(item.get("text", ""))
                for item in done["params"]["outputs"]
                if isinstance(item, dict)
            )
            assert "survived" in rendered
            assert proc.poll() is None

            proc.stdin.write(
                protocol.encode(
                    protocol.request(
                        2,
                        protocol.Method.CELL_RUN,
                        {"id": "after-sig", "code": "21 + 21"},
                    )
                )
            )
            proc.stdin.flush()

            done_after = _read_until_method(proc, protocol.Method.CELL_DONE)
            assert done_after["params"]["status"] == protocol.CellStatus.OK
            rendered_after = " ".join(
                str(item.get("text", ""))
                for item in done_after["params"]["outputs"]
                if isinstance(item, dict)
            )
            assert "42" in rendered_after

            proc.stdin.write(
                protocol.encode(
                    protocol.notification(protocol.Method.SESSION_EXIT)
                )
            )
            proc.stdin.flush()
            assert proc.wait(timeout=10) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_cancel_timeout_kills_background_children_and_omits_memory_note(
    tmp_path: Path,
) -> None:
    """Cancelling a stuck cell kills its background child process and does not claim OOM."""
    pid_file = tmp_path / "bg.pid"
    child_pid: int | None = None
    with _spawn_supervisor_process(tmp_path, cancel_grace=0.2) as proc:
        assert proc.stdin is not None
        try:
            _read_until_method(proc, protocol.Method.READY)

            code = (
                "import subprocess, sys, time\n"
                "from pathlib import Path\n"
                f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                f"Path({str(pid_file)!r}).write_text(str(child.pid), encoding='utf-8')\n"
                "while True:\n"
                "    try:\n"
                "        time.sleep(10)\n"
                "    except KeyboardInterrupt:\n"
                "        pass\n"
            )
            proc.stdin.write(
                protocol.encode(
                    protocol.request(
                        1,
                        protocol.Method.CELL_RUN,
                        {"id": "bg-fork", "code": code},
                    )
                )
            )
            proc.stdin.flush()

            deadline = time.monotonic() + 10.0
            while not pid_file.is_file() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert pid_file.is_file(), (
                "background child PID file was not written"
            )
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            os.kill(child_pid, 0)

            proc.stdin.write(
                protocol.encode(
                    protocol.notification(protocol.Method.CELL_CANCEL, {})
                )
            )
            proc.stdin.flush()

            done = _read_until_method(proc, protocol.Method.CELL_DONE)
            assert done["params"]["status"] == protocol.CellStatus.STOPPED
            note = done["params"]["outputs"][-1]["text"]
            assert "did not stop" in note
            assert "memory" not in note.lower()

            kill_deadline = time.monotonic() + 5.0
            alive = True
            while time.monotonic() < kill_deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.05)
            assert not alive, f"background child {child_pid} outlived cancel"

            proc.stdin.write(
                protocol.encode(
                    protocol.notification(protocol.Method.SESSION_EXIT)
                )
            )
            proc.stdin.flush()
            assert proc.wait(timeout=10) == 0
        finally:
            if child_pid is not None:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(child_pid, signal.SIGKILL)
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
