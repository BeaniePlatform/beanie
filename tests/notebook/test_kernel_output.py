"""Feature tests for notebook kernel output streaming, size limits, and session updates."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import queue
import select
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest

from beanie._rights import Right
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol, scrub, supervisor, worker
from tests.support.database import dsn_with_database, unique_database_name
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


class _WorktreeWorker(supervisor.Worker):
    """Real worker subprocess launched with `-P` and worktree `PYTHONPATH` so
    worktree changes to `worker.py` are exercised instead of the shared venv."""

    def __init__(
        self, settings: supervisor.Settings, events: queue.Queue[Any]
    ) -> None:
        parent, child = socket.socketpair()
        env = environment_without_coverage()
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{REPOSITORY}:{existing}" if existing else str(REPOSITORY)
        )
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-P",
                "-m",
                supervisor.WORKER_MODULE,
                str(child.fileno()),
                "--max-message",
                str(settings.max_message),
                *settings.worker_args,
            ],
            pass_fds=(child.fileno(),),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            close_fds=True,
            start_new_session=True,
        )
        child.close()
        self.sock = parent
        self.ready = False
        self.exit_code: int | None = None
        self._file = parent.makefile("rb")
        self._lock = threading.Lock()
        self._events = events
        self._limit = settings.max_message
        for target in (
            self._read_socket,
            self._read_raw("stdout"),
            self._read_raw("stderr"),
        ):
            threading.Thread(target=target, daemon=True).start()


class _WorktreeSupervisor(supervisor.Supervisor):
    def spawn(self) -> None:
        self.worker = _WorktreeWorker(self.settings, self.events)
        self.start_by = time.monotonic() + self.settings.start_timeout


class _PipeSession:
    """Drives a real `_WorktreeSupervisor` over real OS pipes."""

    def __init__(self, settings: supervisor.Settings | None = None) -> None:
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        self._in_r = os.fdopen(in_r, "rb")
        self.stdin = os.fdopen(in_w, "wb", buffering=0)
        self.stdout = os.fdopen(out_r, "rb")
        self._out_w = os.fdopen(out_w, "wb", buffering=0)
        self.supervisor = _WorktreeSupervisor(
            self._in_r, self._out_w, settings
        )
        self.returncode: int | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            self.returncode = self.supervisor.run()
        finally:
            self._out_w.close()

    def send(self, message: dict[str, Any]) -> None:
        self.stdin.write(protocol.encode(message))
        self.stdin.flush()

    def read(self, timeout: float = 5.0) -> dict[str, Any] | None:
        ready, _, _ = select.select([self.stdout], [], [], timeout)
        if not ready:
            return None
        line = self.stdout.readline()
        if not line:
            return None
        return json.loads(line.decode("utf-8"))

    def close(self) -> int | None:
        with contextlib.suppress(OSError, ValueError):
            self.stdin.close()
        self._thread.join(timeout=5.0)
        with contextlib.suppress(OSError, ValueError):
            self._in_r.close()
        with contextlib.suppress(OSError, ValueError):
            self.stdout.close()
        return self.returncode


@contextlib.contextmanager
def _worktree_session(
    settings: supervisor.Settings | None = None,
) -> Iterator[_PipeSession]:
    session = _PipeSession(settings)
    try:
        yield session
    finally:
        session.close()


def _start_supervisor(
    *extra_args: str,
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
            *extra_args,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def _read_message(
    proc: subprocess.Popen[bytes], timeout: float = 5.0
) -> dict[str, Any] | None:
    assert proc.stdout is not None
    ready, _, _ = select.select([proc.stdout], [], [], timeout)
    if not ready:
        return None
    line = proc.stdout.readline()
    if not line:
        return None
    return json.loads(line.decode("utf-8"))


def _send_message(
    proc: subprocess.Popen[bytes], message: dict[str, Any]
) -> None:
    assert proc.stdin is not None
    proc.stdin.write(protocol.encode(message))
    proc.stdin.flush()


def test_finish_cell_fits_large_raw_output_within_max_message() -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(
        io.BytesIO(),
        out,
        supervisor.Settings(max_message=1024, max_output=8192),
    )
    sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    sup.cell = "c-big-raw"
    sup.cell_request = 1
    sup.cell_answered = True
    sup.output.begin(8192)
    sup.output.items.append(
        {"type": "stream", "name": "stdout", "text": "x" * 4000}
    )

    sup.finish_cell(
        protocol.CellStatus.KILLED, "the notebook process ended", None
    )
    sup.writer.close()

    messages = _decode_lines(out)
    done = [m for m in messages if m.method == protocol.Method.CELL_DONE]
    assert len(done) == 1
    assert done[0].params["status"] == protocol.CellStatus.KILLED
    outputs = done[0].params["outputs"]
    assert len(outputs) >= 2
    assert outputs[0]["type"] == "stream"
    assert outputs[0]["name"] == "stdout"
    assert outputs[0]["text"].startswith("x" * 100)
    assert any(
        item.get("text") == protocol.TOO_BIG
        for item in outputs
        if isinstance(item, dict)
    )
    encoded = protocol.encode(
        protocol.notification(protocol.Method.CELL_DONE, done[0].params), 1024
    )
    assert len(encoded) <= 1024


def test_live_raw_output_exceeding_max_message_splits_without_dropping_or_crashing() -> (
    None
):
    out = io.BytesIO()
    sup = supervisor.Supervisor(
        io.BytesIO(),
        out,
        supervisor.Settings(max_message=1024, max_output=8192),
    )
    sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    sup.cell = "c-live-big"
    sup.cell_request = 1
    sup.cell_answered = True
    sup.output.begin(8192)
    # Prime forwarded timestamp so chunks accumulate in pending before flush.
    sup.output.forwarded = time.monotonic()

    sup.output.on_raw("stdout", b"a" * 3000)
    sup.output.flush_pending()
    sup.writer.close()

    messages = _decode_lines(out)
    outputs = [m for m in messages if m.method == protocol.Method.CELL_OUTPUT]
    assert len(outputs) >= 3
    for msg in outputs:
        encoded = protocol.encode(
            protocol.notification(protocol.Method.CELL_OUTPUT, msg.params),
            1024,
        )
        assert len(encoded) <= 1024
    combined = "".join(m.params["item"]["text"] for m in outputs)
    assert combined == "a" * 3000


def test_supervisor_run_survives_large_live_raw_output_without_exit_70() -> (
    None
):
    with _start_supervisor(
        "--max-message", "4096", "--max-output", "20000"
    ) as proc:
        try:
            ready = _read_message(proc, timeout=5.0)
            assert ready is not None
            assert ready["method"] == protocol.Method.READY

            _send_message(
                proc,
                protocol.request(
                    1,
                    protocol.Method.CELL_RUN,
                    {
                        "id": "c-flood",
                        "code": "import os\nos.write(1, b'y' * 12000)\n'ok'",
                    },
                ),
            )

            done_msg: dict[str, Any] | None = None
            live_chunks = 0
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                msg = _read_message(proc, timeout=0.5)
                if msg is None:
                    continue
                if msg.get("method") == protocol.Method.CELL_OUTPUT:
                    live_chunks += 1
                elif msg.get("method") == protocol.Method.CELL_DONE:
                    done_msg = msg
                    break

            assert done_msg is not None
            assert done_msg["params"]["status"] == protocol.CellStatus.OK
            assert live_chunks >= 1

            _send_message(
                proc, protocol.notification(protocol.Method.SESSION_EXIT)
            )
            rc = proc.wait(timeout=5)
            assert rc == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_worker_preserves_session_variables_after_system_exit_and_broken_str() -> (
    None
):
    with _worktree_session() as session:
        ready = session.read(timeout=5.0)
        assert ready is not None
        assert ready["method"] == protocol.Method.READY

        def run_and_wait(ident: int, cid: str, code: str) -> dict[str, Any]:
            session.send(
                protocol.request(
                    ident,
                    protocol.Method.CELL_RUN,
                    {"id": cid, "code": code},
                )
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                msg = session.read(timeout=0.5)
                if msg is not None and (
                    msg.get("method") == protocol.Method.CELL_DONE
                ):
                    return msg
            raise AssertionError(f"timed out waiting for cell.done ({cid})")

        first = run_and_wait(1, "c1", "saved_value = 'still-here'")
        assert first["params"]["status"] == protocol.CellStatus.OK

        exited = run_and_wait(2, "c2", "exit()")
        assert exited["params"]["status"] == protocol.CellStatus.ERROR
        exit_err = exited["params"]["error"]
        assert exit_err is not None
        assert exit_err["name"] == "SystemExit"
        assert isinstance(exit_err["message"], str)
        assert "SystemExit" in exit_err["trace"]

        broken = run_and_wait(
            3,
            "c3",
            "class Bad(Exception):\n"
            "    def __str__(self):\n"
            "        raise RuntimeError('broken str')\n"
            "raise Bad()\n",
        )
        assert broken["params"]["status"] == protocol.CellStatus.ERROR
        broken_err = broken["params"]["error"]
        assert broken_err is not None
        assert broken_err["name"] == "Bad"
        assert broken_err["message"]
        assert "Bad" in broken_err["trace"]

        custom_base = run_and_wait(
            4,
            "c4",
            "class CustomBase(BaseException):\n"
            "    pass\n"
            "raise CustomBase('not an Exception')\n",
        )
        assert custom_base["params"]["status"] == protocol.CellStatus.ERROR
        assert custom_base["params"]["error"]["name"] == "CustomBase"

        after = run_and_wait(5, "c5", "saved_value")
        assert after["params"]["status"] == protocol.CellStatus.OK
        assert any(
            "still-here" in str(item.get("text", ""))
            for item in after["params"]["outputs"]
        )

        session.send(protocol.notification(protocol.Method.SESSION_EXIT))
        assert session.close() == 0


async def test_worker_defers_session_updates_arriving_during_running_cell() -> (
    None
):
    db_name = unique_database_name("deferred_login")
    login_uri = dsn_with_database(db_name)
    parent, child = socket.socketpair()
    parent.settimeout(3.0)
    task = asyncio.create_task(worker.serve(child))
    reader = parent.makefile("rb")
    try:
        ready = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ready.method == protocol.Method.READY

        def send(msg: dict[str, Any]) -> None:
            parent.sendall(protocol.encode(msg))

        send(
            protocol.request(
                1,
                protocol.Method.CELL_RUN,
                {
                    "id": "c-slow",
                    "code": "import asyncio\nawait asyncio.sleep(0.15)\n'done'",
                },
            )
        )
        ack = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ack.kind == "response"
        assert ack.id == 1

        # Send session.limits, session.rights, session.models, and session.login
        # while the cell is still running.
        send(
            protocol.notification(
                protocol.Method.SESSION_LIMITS, {"limits": {"max_text": 65}}
            )
        )
        rights_json = RightsProfile(
            held={"allowed_items": frozenset({Right.READ})},
            sensitive={"allowed_items": False},
        ).model_dump_json()
        send(
            protocol.notification(
                protocol.Method.SESSION_RIGHTS,
                {"rights": rights_json},
            )
        )
        send(
            protocol.notification(
                protocol.Method.SESSION_MODELS,
                {"models": '{"models": []}'},
            )
        )
        send(
            protocol.notification(
                protocol.Method.SESSION_LOGIN,
                {"uri": login_uri},
            )
        )

        logs: list[str] = []
        while True:
            msg = protocol.decode(await asyncio.to_thread(reader.readline))
            if msg.method == protocol.Method.LOG:
                logs.append(str(msg.params.get("text", "")))
            if msg.method == protocol.Method.CELL_DONE:
                assert msg.params["status"] == protocol.CellStatus.OK
                break

        # None of the session.* updates should have been dropped/ignored.
        assert not any("was ignored" in entry for entry in logs), (
            f"session.* message was ignored during cell run: {logs!r}"
        )

        # Next cell must see the deferred login via setup() with real AsyncDatabase
        # and NOT expose `db` in globals.
        send(
            protocol.request(
                2,
                protocol.Method.CELL_RUN,
                {
                    "id": "c-check-db",
                    "code": (
                        "from beanie.notebook import setup\n"
                        "nb = await setup()\n"
                        "('db' in globals(), nb.db.name, type(nb.db).__name__)"
                    ),
                },
            )
        )
        done2: protocol.Message | None = None
        while True:
            msg = protocol.decode(await asyncio.to_thread(reader.readline))
            if msg.method == protocol.Method.CELL_DONE:
                done2 = msg
                break
        assert done2 is not None
        assert done2.params["status"] == protocol.CellStatus.OK
        text2 = " ".join(
            str(item.get("text", "")) for item in done2.params["outputs"]
        )
        assert f"(False, '{db_name}', 'AsyncDatabase')" in text2

        # Next cell must also see the deferred max_text=65 limit.
        send(
            protocol.request(
                3,
                protocol.Method.CELL_RUN,
                {"id": "c-check-limit", "code": "'z' * 120"},
            )
        )
        done3: protocol.Message | None = None
        while True:
            msg = protocol.decode(await asyncio.to_thread(reader.readline))
            if msg.method == protocol.Method.CELL_DONE:
                done3 = msg
                break
        assert done3 is not None
        assert done3.params["status"] == protocol.CellStatus.OK
        text3 = " ".join(
            str(item.get("text", "")) for item in done3.params["outputs"]
        )
        assert "limit 65" in text3
        assert "z" * 70 not in text3

        send(protocol.notification(protocol.Method.SESSION_EXIT))
        await asyncio.wait_for(task, timeout=5.0)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        reader.close()
        parent.close()
        child.close()


def test_print_streams_live_and_survives_worker_kill_on_cancel() -> None:
    with _worktree_session(supervisor.Settings(cancel_grace=0.4)) as session:
        ready = session.read(timeout=5.0)
        assert ready is not None
        assert ready["method"] == protocol.Method.READY

        session.send(
            protocol.request(
                1,
                protocol.Method.CELL_RUN,
                {
                    "id": "c-print-live",
                    "code": (
                        "print('progress 1 of 3')\n"
                        "print('progress 2 of 3')\n"
                        "while True:\n"
                        "    pass\n"
                    ),
                },
            )
        )

        live_text = ""
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            msg = session.read(timeout=0.2)
            if msg is None:
                continue
            if msg.get("method") == protocol.Method.CELL_OUTPUT:
                live_text += str(msg["params"]["item"].get("text", ""))
                if (
                    "progress 1 of 3" in live_text
                    and "progress 2 of 3" in live_text
                ):
                    break

        assert "progress 1 of 3" in live_text, (
            f"expected live print output before cancel, got {live_text!r}"
        )
        assert "progress 2 of 3" in live_text, (
            f"expected second live print line before cancel, got {live_text!r}"
        )

        session.send(protocol.notification(protocol.Method.CELL_CANCEL, {}))

        done_msg: dict[str, Any] | None = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            msg = session.read(timeout=0.5)
            if msg is None:
                continue
            if msg.get("method") == protocol.Method.CELL_DONE:
                done_msg = msg
                break

        assert done_msg is not None
        assert done_msg["params"]["status"] == protocol.CellStatus.STOPPED
        done_text = "".join(
            str(item.get("text", ""))
            for item in done_msg["params"]["outputs"]
            if isinstance(item, dict)
        )
        assert "progress 1 of 3" in done_text
        assert "progress 2 of 3" in done_text

        session.send(protocol.notification(protocol.Method.SESSION_EXIT))
        assert session.close() == 0


def test_print_streams_live_stdout_stderr_scrubbed_and_not_duplicated_on_ok() -> (
    None
):
    parts = urlsplit(dsn_with_database(unique_database_name("scrub_live")))
    secret = "s3cr3tLivePwd"
    secret_uri = urlunsplit(
        parts._replace(netloc=f"alice:{secret}@{parts.netloc}")
    )
    half = len(secret_uri) // 2

    with _worktree_session() as session:
        ready = session.read(timeout=5.0)
        assert ready is not None
        assert ready["method"] == protocol.Method.READY

        session.send(
            protocol.notification(
                protocol.Method.SESSION_LOGIN, {"uri": secret_uri}
            )
        )
        session.send(
            protocol.request(
                1,
                protocol.Method.CELL_RUN,
                {
                    "id": "c-print-ok",
                    "code": (
                        "import sys, time\n"
                        "print('out-unique-line')\n"
                        "print('err-unique-line', file=sys.stderr)\n"
                        f"print({secret_uri[:half]!r}, end='')\n"
                        f"print({secret_uri[half:]!r})\n"
                        "time.sleep(0.3)\n"
                        "'finished'\n"
                    ),
                },
            )
        )

        live_stdout = ""
        live_stderr = ""
        done_msg: dict[str, Any] | None = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            msg = session.read(timeout=0.2)
            if msg is None:
                continue
            if msg.get("method") == protocol.Method.CELL_OUTPUT:
                item = msg["params"]["item"]
                if item.get("name") == "stdout":
                    live_stdout += str(item.get("text", ""))
                elif item.get("name") == "stderr":
                    live_stderr += str(item.get("text", ""))
            elif msg.get("method") == protocol.Method.CELL_DONE:
                done_msg = msg
                break

        assert done_msg is not None
        assert done_msg["params"]["status"] == protocol.CellStatus.OK
        assert "out-unique-line" in live_stdout
        assert "err-unique-line" in live_stderr
        assert secret not in live_stdout
        assert secret not in live_stderr
        assert scrub.MASK in live_stdout

        done_text = "".join(
            str(item.get("text", ""))
            for item in done_msg["params"]["outputs"]
            if isinstance(item, dict)
        )
        assert done_text.count("out-unique-line") == 1
        assert done_text.count("err-unique-line") == 1
        assert secret not in done_text

        session.send(protocol.notification(protocol.Method.SESSION_EXIT))
        assert session.close() == 0


@pytest.mark.parametrize(
    "running_cell, sent_id",
    [
        (None, "c1"),
        ("c1", "wrong-id"),
    ],
)
def test_supervisor_rejects_unsolicited_or_mismatched_worker_cell_output(
    running_cell: str | None,
    sent_id: str,
) -> None:
    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    stub = _StubWorker(ready=True)
    state: Any = sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    state.worker = stub
    sup.cell = running_cell
    if running_cell is not None:
        sup.cell_request = 1
        sup.cell_answered = True

    sup.on_worker(
        protocol.encode(
            protocol.notification(
                protocol.Method.CELL_OUTPUT,
                {
                    "id": sent_id,
                    "item": {
                        "type": "stream",
                        "name": "stdout",
                        "text": "rogue",
                    },
                },
            )
        )
    )
    sup.writer.close()

    assert stub.killed is True
    assert sup.worker is None
    messages = _decode_lines(out)
    assert any(
        m.method == protocol.Method.LOG
        and "broke the protocol" in str(m.params.get("text", ""))
        for m in messages
    )
    assert not any(m.method == protocol.Method.CELL_OUTPUT for m in messages)


def test_raw_output_last_chunk_flushes_on_tick_before_cell_done() -> None:
    with _start_supervisor() as proc:
        try:
            ready = _read_message(proc, timeout=5.0)
            assert ready is not None
            assert ready["method"] == protocol.Method.READY

            _send_message(
                proc,
                protocol.request(
                    1,
                    protocol.Method.CELL_RUN,
                    {
                        "id": "c-tick-flush",
                        "code": (
                            "import os, time\n"
                            "os.write(1, b'step 1\\n')\n"
                            "time.sleep(0.01)\n"
                            "os.write(1, b'step 2\\n')\n"
                            "time.sleep(1.5)\n"
                        ),
                    },
                ),
            )

            started = time.monotonic()
            step1_at: float | None = None
            step2_at: float | None = None
            done_at: float | None = None
            live_text = ""

            while time.monotonic() - started < 5.0:
                msg = _read_message(proc, timeout=0.2)
                if msg is None:
                    continue
                method = msg.get("method")
                if method == protocol.Method.CELL_OUTPUT:
                    live_text += str(msg["params"]["item"].get("text", ""))
                    if "step 1" in live_text and step1_at is None:
                        step1_at = time.monotonic()
                    if "step 2" in live_text and step2_at is None:
                        step2_at = time.monotonic()
                elif method == protocol.Method.CELL_DONE:
                    done_at = time.monotonic()
                    break

            assert done_at is not None
            assert step1_at is not None
            assert step2_at is not None, (
                f"step 2 stayed stuck in pending until cell.done; live_text={live_text!r}"
            )
            assert step2_at - step1_at <= 0.35, (
                f"step 2 took {step2_at - step1_at:.3f}s after step 1 "
                "(expected flush within FORWARD_SECONDS, not default 1.0s tick)"
            )
            assert done_at - step2_at >= 1.1, (
                f"step 2 arrived too close to cell.done ({done_at - step2_at:.3f}s)"
            )

            _send_message(
                proc, protocol.notification(protocol.Method.SESSION_EXIT)
            )
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_output_buffer_flush_at_and_flush_if_due_in_process() -> None:
    from beanie.notebook._kernel.output_buffer import (
        FORWARD_SECONDS,
        OutputBuffer,
    )

    forwarded: list[dict[str, Any]] = []
    current_cell: str | None = "c-buf"
    buf = OutputBuffer(lambda: current_cell, forwarded.append)
    buf.begin(4096)

    assert buf.flush_at() is None
    buf.flush_if_due()
    assert forwarded == []

    now = time.monotonic()
    buf.forwarded = now
    buf.on_raw("stdout", b"pending-piece")
    due = buf.flush_at()
    assert due is not None
    assert due >= now + FORWARD_SECONDS - 0.01

    # Not yet due -> nothing flushed.
    buf.flush_if_due(now)
    assert forwarded == []

    # Once due -> pending flushed.
    buf.flush_if_due(due + 0.01)
    assert len(forwarded) == 1
    assert forwarded[0]["text"] == "pending-piece"
    assert buf.flush_at() is None


def test_supervisor_handles_non_main_kernel_and_non_text_and_bounded_streamed_outputs() -> (
    None
):
    out = io.BytesIO()
    sup = supervisor.Supervisor(
        io.BytesIO(),
        out,
        supervisor.Settings(max_message=512, max_output=20),
    )
    stub = _StubWorker(ready=True)
    state: Any = sup.ensure("nb-two")
    sup.choose("nb-two")
    state.worker = stub
    sup.cell = "c-nb2"
    sup.cell_request = 1
    sup.cell_answered = True

    # Valid non-text item and oversized text item on non-MAIN kernel.
    sup.forward_output({"type": "chart", "spec": {"x": 1}})
    sup.on_worker(
        protocol.encode(
            protocol.notification(
                protocol.Method.CELL_OUTPUT,
                {
                    "id": "c-nb2",
                    "item": {
                        "type": "stream",
                        "name": "stdout",
                        "text": "hello ",
                    },
                },
            )
        )
    )
    sup.on_worker(
        protocol.encode(
            protocol.notification(
                protocol.Method.CELL_OUTPUT,
                {
                    "id": "c-nb2",
                    "item": {
                        "type": "stream",
                        "name": "stdout",
                        "text": "world",
                    },
                },
            )
        )
    )
    # Exceeding max_output (20 bytes) is forwarded but not accumulated past cap.
    sup.on_worker(
        protocol.encode(
            protocol.notification(
                protocol.Method.CELL_OUTPUT,
                {
                    "id": "c-nb2",
                    "item": {
                        "type": "stream",
                        "name": "stdout",
                        "text": "x" * 50,
                    },
                },
            )
        )
    )
    assert len(sup.streamed_outputs) == 1
    assert sup.streamed_outputs[0]["text"] == "hello world"

    # Malformed non-dict item drops worker with protocol error.
    sup.on_worker(
        protocol.encode(
            protocol.notification(
                protocol.Method.CELL_OUTPUT,
                {"id": "c-nb2", "item": "not-a-dict"},
            )
        )
    )
    sup.writer.close()

    assert stub.killed is True
    messages = _decode_lines(out)
    assert any(
        m.method == protocol.Method.CELL_OUTPUT
        and m.params.get("kernel") == "nb-two"
        for m in messages
    )


async def test_worker_live_emitter_throttles_switches_streams_and_closes() -> (
    None
):
    parent, child = socket.socketpair()
    parent.settimeout(3.0)
    loop = asyncio.get_running_loop()
    link = worker.Link(child, loop, limit=512)
    reader = parent.makefile("rb")
    try:
        emitter = worker._LiveEmitter(link, "c-emit")
        emitter.emit("stdout", "")  # empty is ignored
        emitter.emit("stdout", "first")  # sent immediately
        emitter.emit("stdout", "second")  # queued with timer
        emitter.emit("stderr", "err-line")  # switches stream -> flushes stdout
        await asyncio.sleep(0.08)  # timer flushes stderr
        # Queue a write (arms timer), then age `_sent` so next emit cancels timer.
        emitter.emit("stdout", "armed-")
        emitter.emit("stdout", "timer-")
        emitter._sent = time.monotonic() - 1.0
        emitter.emit("stdout", "cancelled-")
        emitter.emit("stdout", "final-before-close")
        emitter.close()
        emitter.emit("stdout", "ignored-after-close")
        emitter.flush()
        child.shutdown(socket.SHUT_WR)
        child.close()

        received: list[tuple[str, str]] = []
        for line in reader:
            msg = protocol.decode(line)
            if msg.method == protocol.Method.CELL_OUTPUT:
                item = msg.params["item"]
                received.append((item["name"], item["text"]))

        stdout_text = "".join(t for n, t in received if n == "stdout")
        stderr_text = "".join(t for n, t in received if n == "stderr")
        assert (
            stdout_text
            == "firstsecondarmed-timer-cancelled-final-before-close"
        )
        assert stderr_text == "err-line"
    finally:
        reader.close()
        parent.close()
        child.close()


def test_supervisor_tick_kernel_flushes_pending_and_caps_streamed_items_and_kill_none_handle() -> (
    None
):
    from beanie.notebook._kernel.output_buffer import (
        FORWARD_SECONDS,
        MAX_ITEMS,
    )

    out = io.BytesIO()
    sup = supervisor.Supervisor(io.BytesIO(), out)
    sup.ensure(supervisor.MAIN)
    sup.choose(supervisor.MAIN)
    sup.cell = "c-tick-inproc"
    sup.output.begin(4096)
    sup.output.forwarded = time.monotonic()
    sup.output.on_raw("stdout", b"due-chunk")
    sup.output.forwarded = time.monotonic() - FORWARD_SECONDS - 0.1
    sup.tick_kernel()

    # Hit MAX_ITEMS cap in _record_streamed_output.
    sup.streamed_outputs = [{"type": "text", "text": "x"}] * MAX_ITEMS
    sup._record_streamed_output({"type": "text", "text": "over-cap"})
    assert len(sup.streamed_outputs) == MAX_ITEMS

    # Exercise Worker.kill() when one of the handles is None.
    sup.spawn()
    live_worker = sup.worker
    assert live_worker is not None
    if live_worker.proc.stdout is not None:
        live_worker.proc.stdout.close()
        live_worker.proc.stdout = None
    live_worker.kill()
    sup.worker = None
    sup.writer.close()

    messages = _decode_lines(out)
    assert any(
        m.method == protocol.Method.CELL_OUTPUT
        and m.params["item"]["text"] == "due-chunk"
        for m in messages
    )


async def test_worker_logs_unknown_method_and_handles_session_exit_during_running_cell() -> (
    None
):
    parent, child = socket.socketpair()
    parent.settimeout(3.0)
    task = asyncio.create_task(worker.serve(child))
    reader = parent.makefile("rb")
    try:
        ready = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ready.method == protocol.Method.READY

        def send(msg: dict[str, Any]) -> None:
            parent.sendall(protocol.encode(msg))

        send(
            protocol.request(
                1,
                protocol.Method.CELL_RUN,
                {
                    "id": "c-busy",
                    "code": "import asyncio\nawait asyncio.sleep(5.0)",
                },
            )
        )
        ack = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ack.kind == "response"
        assert ack.id == 1

        # A second cell.run while running is not a session.* method -> warning log.
        send(
            protocol.request(
                2,
                protocol.Method.CELL_RUN,
                {"id": "c-dup", "code": "1 + 1"},
            )
        )
        warn = protocol.decode(await asyncio.to_thread(reader.readline))
        assert warn.method == protocol.Method.LOG
        assert "was ignored" in str(warn.params.get("text", ""))

        # SESSION_EXIT while cell is running closes emitter, cancels cell, exits cleanly.
        send(protocol.notification(protocol.Method.SESSION_EXIT))
        await asyncio.wait_for(task, timeout=5.0)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        reader.close()
        parent.close()
        child.close()
