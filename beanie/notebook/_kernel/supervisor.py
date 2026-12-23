"""
The supervisor: PID 1 of a notebook container (design note, section 3b).

It owns the real standard input and output of the container (the pipe to the
runner), speaks the protocol on it, and checks every line in both directions.
The code of the person runs in a separate WORKER process that has no access to
these descriptors: it talks to the supervisor over a socketpair only, and its
own standard output and error are pipes the supervisor reads as plain text. So
a cell that writes to descriptor 1 only makes captured text, never a message.

One thread per source (runner, worker socket, worker stdout, worker stderr)
puts events in a queue; ONE loop handles them, so the state is never shared.
Back pressure: the queues are small, so a worker that prints without end
blocks on its socket instead of filling memory.

Linux only (it needs `pass_fds`). It sets itself non-dumpable, so a process of
the same user cannot open /proc/<pid>/fd/1 and write to the runner pipe.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import logging
import os
import queue
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, BinaryIO

from beanie._env_names import EnvName
from beanie.exceptions import WorkerStuckError
from beanie.notebook._kernel import protocol
from beanie.notebook._kernel.output_buffer import MAX_ITEMS, OutputBuffer
from beanie.notebook._kernel.scrub import for_uri

# The calls of the container (Linux) are used through names typed `Any`: the
# supervisor only runs there, and a checker on another system does not know
# them.
_POSIX_SIGNAL: Any = signal
_POSIX_OS: Any = os
_logger = logging.getLogger(__name__)

WORKER_MODULE = "beanie.notebook._kernel.worker"
QUEUE_SIZE = 8
PR_SET_DUMPABLE = 4
PR_SET_CHILD_SUBREAPER = 36
MAX_OUTPUT = 4_000_000  # bytes of captured text and outputs of one cell
TOO_BIG = protocol.TOO_BIG
RAW_CHUNK = 4096
EXIT_PROTOCOL = 70
MAX_SCRUBBERS = 4  # logins of one session that raw output is wiped of
EXIT_UNPROTECTED = 70  # a protection of the process did not switch on
LOG_TEXT = 500
SESSION_ERROR_TEXT = 2000  # the words about a models error, cut
SEND_SECONDS = 10.0  # the worker must take what we send within this
NEWLINE = b"\n"
LOGS_PER_SECOND = 20  # more log lines than this a second are dropped
MAX_LOGIN = 8192  # the longest connection string of a session
MAIN = "main"  # the kernel a message without a `kernel` is for
KERNEL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass
class Settings:
    cancel_grace: float = 3.0
    start_timeout: float = 30.0
    max_message: int = protocol.MAX_MESSAGE
    max_output: int = MAX_OUTPUT
    # workers of one container (one per notebook), the kernel `main` that the
    # container starts with included
    max_kernels: int = 5
    worker_args: list[str] = field(default_factory=list)


def send_all(sock: socket.socket, data: bytes, seconds: float) -> None:
    """
    Send all of `data` or give up after `seconds`. A plain `sendall` would wait
    for ever on a worker whose reader thread a cell has stopped, and with it
    the whole supervisor (cancel, exit and the clock would never run again).
    """
    view = memoryview(data)
    sent = 0
    deadline = time.monotonic() + seconds
    flag = getattr(socket, "MSG_DONTWAIT", 0)
    while sent < len(view):
        left = deadline - time.monotonic()
        if left <= 0:
            raise WorkerStuckError(
                "the notebook worker did not read messages in time",
                hint="Restart the notebook session.",
            )
        _, writable, _ = select.select([], [sock], [], min(left, 0.5))
        if not writable:
            continue
        try:
            sent += sock.send(view[sent : sent + 65536], flag)
        except BlockingIOError:
            continue


def read_lines(source: BinaryIO, limit: int) -> Iterator[bytes]:
    """
    Lines of at most `limit` bytes. A longer line comes out as its first
    `limit + 2` bytes (so `decode` refuses it by size) and the rest is read and
    thrown away, so one huge line never fills memory.
    """
    while True:
        line = source.readline(limit + 2)
        if not line:
            return
        if not line.endswith(NEWLINE):
            while True:
                rest = source.readline(limit + 2)
                if not rest or rest.endswith(NEWLINE):
                    break
        yield line


def _prctl(option: int, value: int, libc: Any = None) -> str | None:
    """Call prctl(option, value). None when it worked, else what went wrong
    (a protection that did not switch on must not be silent)."""
    try:
        if libc is None:
            libc = ctypes.CDLL(None, use_errno=True)
        result = libc.prctl(option, value, 0, 0, 0)
    except Exception as error:
        return f"{type(error).__name__}: {error}"
    if result != 0:
        number = ctypes.get_errno()
        return f"prctl returned {result} (errno {number})"
    return None


def make_undumpable(libc: Any = None) -> str | None:
    """Keep other processes of this user out of /proc/<pid>/fd and ptrace.
    None when it is done, else the reason it is not."""
    return _prctl(PR_SET_DUMPABLE, 0, libc)


def parent_of(pid: int) -> int | None:
    """The parent of a process (from `/proc/<pid>/stat`), None when it is not
    there or cannot be read."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            text = handle.read()
        return int(text.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def from_outside(sender_pid: int, me: int | None = None) -> bool:
    """Whether a signal came from outside this container (the engine: the
    kernel reports no pid for a sender in another namespace) or from a live
    process whose parent chain reaches PID 1 without passing through us. An
    unknown non-zero sender (already exited or chain deeper than 64) is
    treated as ours so a cell cannot end the supervisor by signaling and
    exiting."""
    if sender_pid == 0:
        return True
    target = os.getpid() if me is None else me
    pid = sender_pid
    seen = 0
    while pid > 1 and seen < 64:
        if pid == target:
            return False
        found = parent_of(pid)
        if found is None:
            return False
        pid = found
        seen += 1
    return pid == 1 and target != 1


def request_stop(supervisor: Supervisor) -> None:
    """The engine asks the supervisor to stop. A flag, so a full event queue
    (a cell that prints without end) cannot lose it; the event only wakes the
    loop sooner."""
    supervisor.stop_requested.set()
    with contextlib.suppress(queue.Full):
        supervisor.events.put_nowait(RunnerEnd())


def watch_signals(supervisor: Supervisor) -> None:
    """Take SIGTERM and SIGINT on a thread of their own (they are blocked in
    all others), and obey only the ones that come from outside."""
    wanted = {signal.SIGTERM, signal.SIGINT}

    def watch() -> None:
        while True:
            info = _POSIX_SIGNAL.sigwaitinfo(wanted)
            if from_outside(info.si_pid):
                request_stop(supervisor)

    threading.Thread(target=watch, daemon=True).start()


STRAY_PASSES = 10  # the most passes of kill_strays


def kill_strays(keep: frozenset[int] = frozenset()) -> None:
    """Kill what a cell left behind: processes whose parent is gone are
    adopted by this supervisor (a subreaper), and they are not in the group of
    a worker that was killed. The workers of the other kernels (`keep`) are
    children of the supervisor too, and are not strays. A process that dies leaves its children to the
    supervisor, so the pass is repeated while it finds one (a limit stops a
    process that comes back at once)."""
    me = os.getpid()
    for _ in range(STRAY_PASSES):
        try:
            entries = os.listdir("/proc")
        except OSError:
            return  # no /proc: nothing to look through
        found = False
        for entry in entries:
            if not entry.isdigit() or int(entry) == me:
                continue
            if int(entry) in keep:
                continue  # the worker of another kernel: alive on purpose
            if parent_of(int(entry)) == me:
                found = True
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.kill(int(entry), _POSIX_SIGNAL.SIGKILL)
        if not found:
            return


def become_reaper(libc: Any = None) -> str | None:
    """
    Take the orphans of the worker, so they are reaped here. The container
    runs WITHOUT an init process: an init (tini) would hold the same pipe as
    this supervisor and a cell could open /proc/1/fd/1; so the supervisor is
    PID 1 and does the reaping itself. None when it is done, else the reason
    it is not.
    """
    return _prctl(PR_SET_CHILD_SUBREAPER, 1, libc)


class Writer:
    """The only writer of the runner pipe: whole lines, on one thread."""

    def __init__(self, out: BinaryIO) -> None:
        self._out = out
        self._cond = threading.Condition()
        self._pending: deque[bytes | None] = deque()
        self._closed = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            while True:
                with self._cond:
                    while not self._pending:
                        self._cond.wait()
                    data = self._pending.popleft()
                    self._cond.notify_all()
                if data is None:
                    return
                try:
                    self._out.write(data)
                    self._out.flush()
                except (OSError, ValueError):
                    return
        finally:
            with self._cond:
                self._closed = True
                self._pending.clear()
                self._cond.notify_all()

    def _enqueue(self, item: bytes | None) -> None:
        with self._cond:
            while len(self._pending) >= QUEUE_SIZE and not self._closed:
                self._cond.wait()
            if self._closed:
                return
            self._pending.append(item)
            self._cond.notify_all()

    def send(self, message: dict[str, Any], limit: int) -> None:
        self._enqueue(protocol.encode(message, limit))

    def close(self) -> None:
        self._enqueue(None)
        self._thread.join(5)


# What the worker gets of the environment of the container (nothing else).
# `BEANIE_NOTEBOOK_MODELS` names the modules that hold the real classes of an
# own image.
WORKER_ENV_KEYS = (
    "PATH",
    "LANG",
    "LC_ALL",
    "HOME",
    "BEANIE_NOTEBOOK_SESSION",
    EnvName.NOTEBOOK_MODELS,
)


@dataclass(frozen=True)
class Tick:
    """Nothing came for a moment: the loop looks at its deadlines."""


@dataclass(frozen=True)
class RunnerLine:
    """One line from the engine."""

    line: bytes


@dataclass(frozen=True)
class RunnerEnd:
    """The engine closed its side, or asked the supervisor to stop."""


@dataclass(frozen=True)
class WorkerLine:
    """One line from the worker, on its socket."""

    worker: Worker
    line: bytes


@dataclass(frozen=True)
class WorkerEnd:
    """The socket of the worker is closed."""

    worker: Worker


@dataclass(frozen=True)
class RawChunk:
    """Bytes the worker wrote to its real stdout or stderr."""

    worker: Worker
    name: str
    chunk: bytes


Event = Tick | RunnerLine | RunnerEnd | WorkerLine | WorkerEnd | RawChunk


class Worker:
    def __init__(self, settings: Settings, events: queue.Queue[Any]) -> None:
        parent, child = socket.socketpair()
        env = {k: os.environ[k] for k in WORKER_ENV_KEYS if k in os.environ}
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-m",
                WORKER_MODULE,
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
        self.exit_code: int | None = None  # set when the reaper got it first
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

    def _read_socket(self) -> None:
        try:
            for line in read_lines(self._file, self._limit):
                self._events.put(WorkerLine(self, line))
        except (OSError, ValueError):
            pass
        self._events.put(WorkerEnd(self))

    def _read_raw(self, name: str) -> Callable[[], None]:
        stream = self.proc.stdout if name == "stdout" else self.proc.stderr

        def run() -> None:
            if stream is None:
                return
            fd = stream.fileno()
            while True:
                try:
                    chunk = os.read(fd, RAW_CHUNK)
                except OSError:
                    return
                if not chunk:
                    return
                self._events.put(RawChunk(self, name, chunk))

        return run

    def send(self, message: dict[str, Any], limit: int) -> None:
        data = protocol.encode(message, limit)
        with self._lock:
            try:
                send_all(self.sock, data, SEND_SECONDS)
            except OSError as error:
                # the worker that is gone is found by its exit; say what failed
                print(
                    "a message could not be sent to the notebook process: "
                    f"{type(error).__name__}",
                    file=sys.stderr,
                    flush=True,
                )

    def kill(self) -> int | None:
        # Check whether the worker already exited BEFORE sending SIGKILL: only
        # an exit code observed before our own signal tells whether the OS
        # (for example, OOM killer) ended it; our own SIGKILL also exits -9.
        prior = self.exit_code
        if prior is None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                prior = self.proc.wait(0.05)
        # the whole group: what a cell started stays in it (the worker leads
        # a session of its own); what left it is found by `kill_strays`
        with contextlib.suppress(ProcessLookupError, OSError):
            _POSIX_OS.killpg(self.proc.pid, _POSIX_SIGNAL.SIGKILL)
        with contextlib.suppress(ProcessLookupError, OSError):
            self.proc.kill()
        with contextlib.suppress(Exception):
            self.sock.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(5)
        for handle in (self._file, self.proc.stdout, self.proc.stderr):
            if handle is not None:
                with contextlib.suppress(OSError, ValueError):
                    handle.close()
        return prior


class KernelState:
    """One kernel of the container: its worker and the cell that runs in it.
    The container holds one for each notebook of the person."""

    def __init__(
        self,
        name: str,
        forward: Callable[[KernelState, dict[str, Any]], None],
        scrubbers: list[Any],
    ) -> None:
        self.name = name
        self.worker: Worker | None = None
        self.cell: str | None = None  # id of the cell that runs
        self.cell_request: int | str | None = None  # its cell.run request id
        self.cell_answered = False
        # what the cell wrote to its real stdout and stderr
        self.output = OutputBuffer(
            lambda: self.cell, lambda i: forward(self, i)
        )
        self.output.scrubbers = list(scrubbers)
        # live cell.output items from the worker, kept in case the worker dies
        self.streamed_outputs: list[dict[str, Any]] = []
        self.streamed_bytes = 0
        self.waiting_run: tuple[int | str, protocol.Message] | None = (
            None  # until the worker is up
        )
        self.cancel_at: float | None = None
        self.start_by: float | None = None
        # session.* data that came while a cell ran: the worker is busy with
        # the cell and would not take it
        self.session_waits = False
        self.last_ready = 0.0


def _per_kernel(name: str) -> property:
    """The state of the kernel the supervisor is handling now, under the
    names the supervisor always had (so the code of one kernel reads as
    before and the tests of it keep working)."""

    def get(self: Supervisor) -> Any:
        return getattr(self.current, name)

    def put(self: Supervisor, value: Any) -> None:
        setattr(self.current, name, value)

    return property(get, put)


class Supervisor:
    worker = _per_kernel("worker")
    cell = _per_kernel("cell")
    cell_request = _per_kernel("cell_request")
    cell_answered = _per_kernel("cell_answered")
    output = _per_kernel("output")
    streamed_outputs = _per_kernel("streamed_outputs")
    streamed_bytes = _per_kernel("streamed_bytes")
    waiting_run = _per_kernel("waiting_run")
    cancel_at = _per_kernel("cancel_at")
    start_by = _per_kernel("start_by")
    session_waits = _per_kernel("session_waits")
    last_ready = _per_kernel("last_ready")

    def __init__(
        self, source: BinaryIO, out: BinaryIO, settings: Settings | None = None
    ) -> None:
        self.settings = settings or Settings()
        self.events: queue.Queue[Any] = queue.Queue(QUEUE_SIZE)
        self.stop_requested = threading.Event()
        self.writer = Writer(out)
        self._source = source
        # the kernels of the container by name; `current` is the one an event
        # is being handled for (a message without a kernel is for MAIN)
        self.kernels: dict[str, KernelState] = {}
        self._current: KernelState | None = None
        self.scrubbers: list[Any] = []
        self.log_rate = protocol.RateLimit(LOGS_PER_SECOND)
        self.heard = False
        self.limits: dict[str, int] | None = (
            None  # the numbers of the cuts, until a worker has them
        )
        self.models: str | None = (
            None  # the description, until a worker has it
        )
        self.rights: str | None = (
            None  # the rights profile of the role, until a worker has it
        )
        self.login: str | None = (
            None  # a secret: never logged, never sent back
        )
        self.backlog: deque[Event] = deque()  # events set aside

    # -- the kernels -----------------------------------------------------------

    @property
    def current(self) -> KernelState:
        """The kernel that is being handled; MAIN when none was chosen."""
        if self._current is None:
            self._current = self.ensure(MAIN)
        return self._current

    def ensure(self, name: str) -> KernelState:
        """The kernel of this name; it is made when there is none."""
        known = self.kernels.get(name)
        if known is None:
            known = KernelState(name, self.forward_output_of, self.scrubbers)
            self.kernels[name] = known
        return known

    def choose(self, name: str) -> KernelState:
        """Handle what comes next for this kernel (it must exist)."""
        chosen = self.kernels[name]
        self._current = chosen
        return chosen

    def owner_of(self, worker: Any) -> KernelState | None:
        """The kernel whose worker this is (None: it was dropped)."""
        for known in self.kernels.values():
            if known.worker is worker:
                return known
        return None

    def choose_owner(self, worker: Any) -> None:
        owner = self.owner_of(worker)
        if owner is not None:
            self._current = owner

    def live_pids(self) -> frozenset[int]:
        return frozenset(
            k.worker.proc.pid for k in self.kernels.values() if k.worker
        )

    @staticmethod
    def kernel_name(message: protocol.Message) -> str:
        """The kernel a message names; one without a name is for MAIN."""
        name = message.params.get("kernel", MAIN)
        if not isinstance(name, str) or not KERNEL_NAME.fullmatch(name):
            raise protocol.ProtocolError(
                "a kernel is named by 1 to 64 letters, digits, - or _",
                hint="Use a valid kernel name of 1 to 64 letters, digits, - or _.",
            )
        return name

    # -- sending ---------------------------------------------------------------

    def to_runner(self, message: dict[str, Any]) -> None:
        """Tell the runner. What is about a kernel other than MAIN names it
        (what has no name is about MAIN, as before)."""
        name = self.current.name if self._current is not None else MAIN
        params = message.get("params")
        if name != MAIN and isinstance(params, dict) and "method" in message:
            message = {**message, "params": {**params, "kernel": name}}
        self.writer.send(message, self.settings.max_message)

    def log(self, level: str, text: str) -> None:
        self.to_runner(
            protocol.notification(
                protocol.Method.LOG, {"level": level, "text": text[:1000]}
            )
        )
        print(text, file=sys.stderr, flush=True)

    # -- the worker ------------------------------------------------------------

    def spawn(self) -> None:
        self.worker = Worker(self.settings, self.events)
        self.start_by = time.monotonic() + self.settings.start_timeout

    def drop_worker(
        self,
        reason: str,
        status: protocol.CellStatus = protocol.CellStatus.KILLED,
        *,
        died: bool = False,
    ) -> None:
        """Drop the worker. `died` says it ended by itself: only then its exit
        status tells of memory; after our own kill it says nothing (a kill of
        ours is a -9 too)."""
        worker, self.worker = self.worker, None
        self.start_by = None
        self.cancel_at = None
        self.waiting_run = None
        code = None
        if worker is not None:
            ended = worker.kill()
            if died:
                code = ended
            # and what the cell left behind (not the workers of the others)
            kill_strays(self.live_pids())
        if self.cell is None:
            return
        if self.cell_answered:
            self.finish_cell(status, reason, code)
            return
        if self.cell_request is not None:
            self.to_runner(
                protocol.error_response(
                    self.cell_request, protocol.ErrorCode.GONE, reason
                )
            )
        self.end_cell()

    def end_cell(self) -> None:
        """The cell is over, whichever way: forget all of its state. The one
        place that does it (drop_worker, finish_cell and send_done)."""
        self.cell = None
        self.cell_request = None
        self.cell_answered = False
        self.output.end()
        self.streamed_outputs = []
        self.streamed_bytes = 0

    def forward_output(self, item: dict[str, Any]) -> None:
        """Tell the runner a piece of what the cell wrote to its output,
        splitting oversized text so every message fits `max_message`."""
        text = item.get("text")
        if isinstance(text, str):
            name = self.current.name if self._current is not None else MAIN

            def build(chunk: str) -> dict[str, Any]:
                params: dict[str, Any] = {
                    "id": self.cell,
                    "item": {**item, "text": chunk},
                }
                if name != MAIN:
                    params["kernel"] = name
                return protocol.notification(
                    protocol.Method.CELL_OUTPUT, params
                )

            for chunk in protocol.split_text_for_message(
                build, text, self.settings.max_message
            ):
                self.to_runner(
                    protocol.notification(
                        protocol.Method.CELL_OUTPUT,
                        {"id": self.cell, "item": {**item, "text": chunk}},
                    )
                )
            return
        self.to_runner(
            protocol.notification(
                protocol.Method.CELL_OUTPUT, {"id": self.cell, "item": item}
            )
        )

    def _record_streamed_output(self, item: dict[str, Any]) -> None:
        """Keep a bounded copy of worker-streamed `cell.output` items so
        `finish_cell` preserves live `print` output if the worker is killed."""
        text = item.get("text")
        size = len(text.encode("utf-8")) if isinstance(text, str) else 0
        if self.streamed_bytes + size > self.settings.max_output:
            return
        self.streamed_bytes += size
        if (
            item.get("type") == "stream"
            and isinstance(item.get("name"), str)
            and isinstance(text, str)
            and self.streamed_outputs
            and self.streamed_outputs[-1].get("type") == "stream"
            and self.streamed_outputs[-1].get("name") == item["name"]
        ):
            self.streamed_outputs[-1]["text"] += text
            return
        if len(self.streamed_outputs) < MAX_ITEMS:
            self.streamed_outputs.append(dict(item))

    def forward_output_of(
        self, kernel: KernelState, item: dict[str, Any]
    ) -> None:
        self.choose(kernel.name)
        self.forward_output(item)

    def finish_cell(
        self, status: protocol.CellStatus, reason: str, code: int | None
    ) -> None:
        note = reason
        if code == -9:
            note += (
                " (it was killed, probably for using more memory than allowed)"
            )
        self.output.drain_held()
        outputs = [
            *self.output.items,
            *self.streamed_outputs,
            {"type": "text", "text": note},
        ]
        self.send_fitting(
            {
                "id": self.cell,
                "status": status,
                "outputs": outputs,
                "error": None,
            }
        )
        self.end_cell()

    # -- events ----------------------------------------------------------------

    def run(self) -> int:
        threading.Thread(target=self._read_runner, daemon=True).start()
        self.ensure(MAIN)
        self.choose(MAIN)
        self.spawn()
        while True:
            if self.stop_requested.is_set():
                self.shutdown()
                return 0
            timeout = self._next_deadline()
            if self.backlog:
                event = self.backlog.popleft()
            else:
                try:
                    event = self.events.get(timeout=timeout)
                except queue.Empty:
                    event = Tick()
            try:
                done = self.handle(event)
            except protocol.ProtocolError as error:
                return self.fatal(str(error))
            except WorkerStuckError:
                self.drop_worker(
                    "the notebook process did not read its messages, so it "
                    "was ended"
                )
                continue
            if done is not None:
                self.shutdown()
                return done
            self.check_deadlines()

    def check_deadlines(self) -> None:
        """Look at the deadlines of every kernel when one has passed. The
        loop looks after each event, so a kernel that prints without end
        does not keep the deadline of another from being kept."""
        now = time.monotonic()
        if any(
            t is not None and t <= now
            for k in self.kernels.values()
            for t in (k.cancel_at, k.start_by, k.output.flush_at())
        ):
            self.on_tick()

    def _next_deadline(self) -> float:
        times = [
            t
            for k in self.kernels.values()
            for t in (k.cancel_at, k.start_by, k.output.flush_at())
            if t is not None
        ]
        if not self.kernels:
            return 1.0
        if not times:
            return 1.0
        return max(0.0, min(min(times) - time.monotonic(), 1.0))

    def _read_runner(self) -> None:
        try:
            for line in read_lines(self._source, self.settings.max_message):
                self.events.put(RunnerLine(line))
        except (OSError, ValueError):
            pass
        self.events.put(RunnerEnd())

    def fatal(self, text: str) -> int:
        self.log("error", f"protocol error: {text}")
        self.shutdown()
        return EXIT_PROTOCOL

    def shutdown(self) -> None:
        for known in self.kernels.values():
            if known.worker is not None:
                known.worker.kill()
                known.worker = None
        self.writer.close()

    def handle(self, event: Event) -> int | None:
        match event:
            case Tick():
                self.on_tick()
            case RunnerLine(line):
                return self.on_runner(line)
            case RunnerEnd():
                return 0
            case WorkerLine(worker, line) if self.owner_of(worker):
                self.choose_owner(worker)
                self.on_worker(line)
            case RawChunk(worker, name, chunk) if self.owner_of(worker):
                self.choose_owner(worker)
                self.output.on_raw(name, chunk)
            case WorkerEnd(worker) if self.owner_of(worker):
                self.choose_owner(worker)
                self.drop_worker("the notebook process ended", died=True)
            # anything else is an event of a worker that was dropped
        return None

    def reap(self) -> None:
        """Collect the children that ended: the orphans of the worker."""
        if sys.platform == "win32":  # the kernel runs on Linux; this keeps
            return  # the type checker of a Windows machine quiet
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            for known in self.kernels.values():
                if known.worker is not None and pid == known.worker.proc.pid:
                    known.worker.exit_code = os.waitstatus_to_exitcode(status)

    def on_tick(self) -> None:
        self.reap()
        for name in list(self.kernels):
            if name in self.kernels:
                self.choose(name)
                self.tick_kernel()

    def tick_kernel(self) -> None:
        now = time.monotonic()
        worker = self.worker
        if (
            not self.heard
            and worker is not None
            and worker.ready
            and now - self.last_ready >= 1.0
        ):
            # Said once, `ready` can be lost when the runner attaches late:
            # say it again until the runner has spoken.
            self.last_ready = now
            self.to_runner(protocol.ready())
        if self.cancel_at is not None and now >= self.cancel_at:
            self.drop_worker(
                "the cell did not stop, so the notebook process was ended",
                protocol.CellStatus.STOPPED,
            )
        elif self.start_by is not None and now >= self.start_by:
            self.drop_worker("the notebook process did not start in time")
        else:
            self.output.flush_if_due(now)

    # -- from the runner ---------------------------------------------------------

    def on_runner(self, line: bytes) -> int | None:
        self.heard = True
        message = protocol.decode(line, self.settings.max_message)
        protocol.check_to_kernel(message)
        if message.method == protocol.Method.SESSION_EXIT:
            return 0
        if message.method == protocol.Method.SESSION_LIMITS:
            self.take_limits(message)
            return None
        if message.method == protocol.Method.SESSION_MODELS:
            self.take_models(message)
            return None
        if message.method == protocol.Method.SESSION_RIGHTS:
            self.take_rights(message)
            return None
        if message.method == protocol.Method.SESSION_LOGIN:
            self.take_login(message)
            return None
        if message.method == protocol.Method.KERNEL_CLOSE:
            self.close_kernel(self.kernel_name(message))
            return None
        if message.method == protocol.Method.CELL_CANCEL:
            name = self.kernel_name(message)
            if name in self.kernels:
                self.choose(name)
                if self.waiting_run is not None:
                    self.cancel_waiting_run(self.waiting_run[0])
                elif self.cell is not None and self.worker is not None:
                    self.worker.send(
                        protocol.notification(protocol.Method.CELL_CANCEL, {}),
                        self.settings.max_message,
                    )
                    self.cancel_at = (
                        time.monotonic() + self.settings.cancel_grace
                    )
            return None
        self.on_cell_run(message)
        return None

    def close_kernel(self, name: str) -> None:
        """End one kernel (its notebook was closed or restarted); the others
        and the container stay."""
        if name not in self.kernels:
            return
        self.choose(name)
        self.drop_worker("the notebook was closed")
        del self.kernels[name]
        self._current = None

    def hand_to_kernels(self, give: Callable[[Worker], None]) -> None:
        """Give session data to the worker of every kernel that can take it
        now; a kernel that runs a cell gets it when the cell is done."""
        for name in list(self.kernels):
            self.choose(name)
            worker = self.worker
            if worker is not None and worker.ready:
                if self.cell is None:
                    try:
                        give(worker)
                    except WorkerStuckError:
                        # this kernel only: the others still get the data
                        self.drop_worker(
                            "the notebook process did not read its "
                            "messages, so it was ended"
                        )
                else:
                    self.session_waits = True

    def take_limits(self, message: protocol.Message) -> None:
        """The numbers at which the worker cuts what a cell makes: data of the
        panel, kept in memory and handed to the worker (and to every worker
        started after it) BEFORE the models and the login."""
        numbers = message.params.get("limits")
        if not protocol.limits_fit(numbers):
            raise protocol.ProtocolError(
                "session.limits needs whole numbers of known limits",
                hint="Send whole numbers within the bounds of NotebookLimits.",
            )
        self.limits = dict(numbers) if isinstance(numbers, dict) else None
        self.hand_to_kernels(self.give_limits)

    def give_limits(self, worker: Worker) -> None:
        if self.limits is not None:
            worker.send(
                protocol.notification(
                    protocol.Method.SESSION_LIMITS, {"limits": self.limits}
                ),
                self.settings.max_message,
            )

    def take_models(self, message: protocol.Message) -> None:
        """The description of the models: data, kept in memory and handed to
        the worker (and to every worker started after it) BEFORE the login, so
        the classes are built when the worker connects. Never interpreted
        here."""
        text = message.params.get("models")
        if not isinstance(text, str) or not protocol.models_fit(text):
            raise protocol.ProtocolError(
                "session.models needs a description of a size",
                hint="Keep the model description within MAX_MODELS.",
            )
        self.models = text
        self.hand_to_kernels(self.give_models)

    def give_models(self, worker: Worker) -> None:
        if self.models is not None:
            worker.send(
                protocol.notification(
                    protocol.Method.SESSION_MODELS, {"models": self.models}
                ),
                self.settings.max_message,
            )

    def take_rights(self, message: protocol.Message) -> None:
        """The rights profile of the role: data, kept in memory and handed to
        the worker (and to every worker started after it) BEFORE the login,
        so the database of the cells is fenced when the worker connects.
        Never interpreted here."""
        text = message.params.get("rights")
        if not isinstance(text, str) or not protocol.rights_fit(text):
            raise protocol.ProtocolError(
                "session.rights needs a rights profile of a size",
                hint="Keep the rights profile within MAX_RIGHTS.",
            )
        self.rights = text
        self.hand_to_kernels(self.give_rights)

    def give_rights(self, worker: Worker) -> None:
        if self.rights is not None:
            worker.send(
                protocol.notification(
                    protocol.Method.SESSION_RIGHTS, {"rights": self.rights}
                ),
                self.settings.max_message,
            )

    def take_login(self, message: protocol.Message) -> None:
        """The connection string of the session: kept in memory, handed to the
        worker that runs the cells (and to every worker started after it). It
        is not put in any log and not echoed to the runner."""
        uri = message.params.get("uri")
        if not isinstance(uri, str) or not 0 < len(uri) <= MAX_LOGIN:
            raise protocol.ProtocolError(
                "session.login needs a short uri",
                hint="Send a non-empty connection URI within MAX_LOGIN characters.",
            )
        self.login = uri
        self.scrubbers = [*self.scrubbers, for_uri(uri)][-MAX_SCRUBBERS:]
        for known in self.kernels.values():
            known.output.scrubbers = list(self.scrubbers)
        self.hand_to_kernels(self.give_login)

    def give_login(self, worker: Worker) -> None:
        if self.login is not None:
            worker.send(
                protocol.notification(
                    protocol.Method.SESSION_LOGIN, {"uri": self.login}
                ),
                self.settings.max_message,
            )

    def cancel_waiting_run(self, ident: int | str) -> None:
        """Cancel a cell that has not been sent to the worker yet."""
        self.waiting_run = None
        self.cancel_at = None
        self.cell_answered = True
        self.to_runner(protocol.response(ident, {"started": True}))
        self.to_runner(
            protocol.notification(
                protocol.Method.CELL_DONE,
                {
                    "id": self.cell,
                    "status": protocol.CellStatus.STOPPED,
                    "outputs": [],
                    "error": None,
                },
            )
        )
        self.end_cell()

    def on_cell_run(self, message: protocol.Message) -> None:
        ident = message.id
        if ident is None:
            raise protocol.ProtocolError(
                "cell.run needs an id",
                hint="Send a JSON-RPC request id with cell.run.",
            )
        code = message.params.get("code", "")
        if not isinstance(code, str):
            self.to_runner(
                protocol.error_response(
                    ident,
                    protocol.ErrorCode.INVALID_PARAMS,
                    "cell.run code must be a string",
                )
            )
            return
        name = self.kernel_name(message)
        if name not in self.kernels:
            if len(self.kernels) >= self.settings.max_kernels:
                self.to_runner(
                    protocol.error_response(
                        ident,
                        protocol.ErrorCode.LIMIT,
                        f"this container runs {self.settings.max_kernels} "
                        "kernels, the most allowed",
                    )
                )
                return
            self.ensure(name)
        self.choose(name)
        if self.cell is not None or self.waiting_run is not None:
            self.to_runner(
                protocol.error_response(
                    ident,
                    protocol.ErrorCode.LIMIT,
                    "a cell is running already",
                )
            )
            return
        self.cell = str(message.params.get("id", ""))
        self.cell_request = ident
        self.cell_answered = False
        self.output.begin(self.settings.max_output)
        if self.worker is None:
            self.spawn()
        if self.worker is not None and self.worker.ready:
            self.forward_run(message)
        else:
            self.waiting_run = (ident, message)

    def forward_run(self, message: protocol.Message) -> None:
        if self.worker is None:
            return
        ident = message.id
        if ident is None:
            raise protocol.ProtocolError(
                "cell.run needs an id",
                hint="Send a JSON-RPC request id with cell.run.",
            )
        self.worker.send(
            protocol.request(ident, protocol.Method.CELL_RUN, message.params),
            self.settings.max_message,
        )

    # -- from the worker ---------------------------------------------------------

    def on_worker(self, line: bytes) -> None:
        worker = self.worker
        if worker is None:
            return
        try:
            message = protocol.decode(line, self.settings.max_message)
            protocol.check_from_kernel(message)
            self.route(worker, message)
        except protocol.ProtocolError as error:
            self.log(
                "error", f"the notebook process broke the protocol: {error}"
            )
            self.drop_worker(
                "the notebook process broke the protocol and was ended"
            )
        except Exception as error:
            _logger.exception("unexpected error handling worker message")
            self.log(
                "error",
                "the notebook process caused an unexpected error: "
                f"{type(error).__name__}: {error}",
            )
            self.drop_worker(
                "the notebook process broke the protocol and was ended"
            )

    def route(self, worker: Worker, message: protocol.Message) -> None:
        method = message.method
        if message.kind == "notification" and method == protocol.Method.READY:
            worker.ready = True
            self.start_by = None
            self.give_limits(worker)
            self.give_rights(worker)
            self.give_models(worker)
            self.give_login(worker)
            self.session_waits = False  # a worker that is ready has all
            if self.waiting_run is not None:
                (_, run), self.waiting_run = self.waiting_run, None
                self.forward_run(run)
            elif self.cell is None:
                self.to_runner(protocol.ready())
            return
        if message.kind in ("response", "error"):
            ident = message.id
            if (
                ident is None
                or ident != self.cell_request
                or self.cell_answered
            ):
                raise protocol.ProtocolError(
                    f"an answer for the id {ident!r}, which waits for none",
                    hint="Restart the notebook session.",
                )
            self.cell_answered = True
            self.to_runner(
                protocol.response(ident, message.result)
                if message.kind == "response"
                else {
                    "jsonrpc": "2.0",
                    "id": message.id,
                    "error": message.error,
                }
            )
            return
        if method == protocol.Method.CELL_OUTPUT:
            if self.cell is None or message.params.get("id") != self.cell:
                raise protocol.ProtocolError(
                    "cell.output for a cell that does not run",
                    hint="Restart the notebook session.",
                )
            item = message.params.get("item")
            if not isinstance(item, dict):
                raise protocol.ProtocolError(
                    "cell.output item must be an object",
                    hint="Restart the notebook session.",
                )
            self._record_streamed_output(item)
            self.forward_output(item)
            return
        if method == protocol.Method.CELL_DONE:
            if message.params.get("id") != self.cell:
                raise protocol.ProtocolError(
                    "cell.done for a cell that does not run",
                    hint="Restart the notebook session.",
                )
            protocol.check_cell_done(message.params)
            self.cancel_at = None
            self.settle_raw(worker)
            self.send_done(message.params)
            return
        if method == protocol.Method.SESSION_ERROR:
            text = str(message.params.get("text", ""))[:SESSION_ERROR_TEXT]
            self.to_runner(
                protocol.notification(
                    protocol.Method.SESSION_ERROR, {"text": text}
                )
            )
            return
        if method == protocol.Method.LOG:
            try:
                self.log_rate.hit()
            except protocol.ProtocolError:
                return  # too many logs: the rest are dropped, not forwarded
            text = str(message.params.get("text", ""))[:LOG_TEXT]
            level = str(message.params.get("level", ""))[:20]
            self.to_runner(
                protocol.notification(
                    protocol.Method.LOG, {"level": level, "text": text}
                )
            )
            return
        raise protocol.ProtocolError(
            f"unexpected {method!r} from the notebook process",
            hint="Use a notebook image built with the same Beanie version as the panel.",
        )

    def send_done(self, params: dict[str, Any]) -> None:
        self.output.drain_held()
        outputs = list(self.output.items) + list(params.get("outputs") or [])
        body = {**params, "outputs": outputs, "id": self.cell}
        self.send_fitting(body)
        self.end_cell()
        self.hand_over_session()

    def hand_over_session(self) -> None:
        """What came during the cell goes to the worker now that it is free
        (the limits, then the models, then the login). A worker that is gone
        gets all three when the next one is ready."""
        waiting, self.session_waits = self.session_waits, False
        worker = self.worker
        if waiting and worker is not None and worker.ready:
            self.give_limits(worker)
            self.give_rights(worker)
            self.give_models(worker)
            self.give_login(worker)

    def send_fitting(self, body: dict[str, Any]) -> None:
        """Send `cell.done` as one message the runner takes
        (`protocol.fit_done`)."""
        self.to_runner(
            protocol.notification(
                protocol.Method.CELL_DONE,
                protocol.fit_done(body, self.settings.max_message),
            )
        )

    def settle_raw(self, worker: Worker) -> None:
        """
        Text a cell wrote to its real output is read by threads, so it can
        still be on its way when `cell.done` arrives. Wait (a moment) for it,
        so the output of the cell is complete; other events are kept for later.
        """
        streams = [s for s in (worker.proc.stdout, worker.proc.stderr) if s]
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            pending = False
            with contextlib.suppress(OSError, ValueError):
                pending = bool(select.select(streams, [], [], 0)[0])
            try:
                event = self.events.get(timeout=0.01)
            except queue.Empty:
                if not pending:
                    return
                continue
            if isinstance(event, RawChunk) and event.worker is worker:
                self.output.on_raw(event.name, event.chunk)
            else:
                self.backlog.append(event)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="beanie.notebook._kernel.supervisor")
    parser.add_argument("--cancel-grace", type=float, default=3.0)
    parser.add_argument("--start-timeout", type=float, default=30.0)
    parser.add_argument(
        "--max-message", type=int, default=protocol.MAX_MESSAGE
    )
    parser.add_argument("--max-output", type=int, default=MAX_OUTPUT)
    args = parser.parse_args(argv)
    # signals are taken by one thread, before any other thread exists
    _POSIX_SIGNAL.pthread_sigmask(
        _POSIX_SIGNAL.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT}
    )
    # a protection that is not on ends the supervisor before any worker or
    # cell exists: a cell could otherwise read the pipe of the runner or
    # leave orphans
    for what, problem in (
        ("make the process undumpable", make_undumpable()),
        ("become the reaper of the orphans", become_reaper()),
    ):
        if problem is not None:
            sys.stderr.write(
                f"beanie.notebook._kernel.supervisor: cannot {what}: {problem}\n"
            )
            return EXIT_UNPROTECTED
    # the real pipes: take them, then leave 0 and 1 on /dev/null so nothing
    # printed by accident in this process can reach the runner
    source = os.fdopen(os.dup(0), "rb")
    out = os.fdopen(os.dup(1), "wb", buffering=0)
    quiet = os.open(os.devnull, os.O_RDWR)
    os.dup2(quiet, 0)
    os.dup2(quiet, 1)
    os.close(quiet)
    supervisor = Supervisor(
        source,
        out,
        Settings(
            cancel_grace=args.cancel_grace,
            start_timeout=args.start_timeout,
            max_message=args.max_message,
            max_output=args.max_output,
        ),
    )

    # `docker stop` sends SIGTERM from outside: that ends the session. The
    # same signal from a cell (PID 1 gets it from a process of the container)
    # is not obeyed.
    watch_signals(supervisor)
    return supervisor.run()


if __name__ == "__main__":
    raise SystemExit(main())
