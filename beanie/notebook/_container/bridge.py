"""
The runner side of one notebook session (design note, sections 3 and 3b).

A `Bridge` holds the pipe of one container. It speaks the line protocol with
the supervisor inside, runs cells, and keeps the live output. The kernel asks nothing of the runner: it
only tells the output of a cell. The person is never read from a message: the
pipe is the identity, and the protocol layer drops any identity field a
message carries.

Every line is checked (size, JSON-RPC shape, who may send what, the id of the
answer). A line that breaks a rule ends the session.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import beanie
from beanie.exceptions import ContainerError
from beanie.notebook._container.executor import Channel
from beanie.notebook._kernel import protocol
from beanie.notebook._kernel.scrub import Scrubber

log = logging.getLogger("beanie.notebook.runner")

StopHandler = Callable[[str], Awaitable[None]]
KernelStopHandler = Callable[[str, str], Awaitable[None]]  # kernel, reason
MAIN = "main"  # the kernel a message without a name is for
KEEP_LOGS = 100
LOG_TEXT = 500
SESSION_ERROR_TEXT = 2000
LIVE_ITEMS = 2000
LIVE_TEXT = 100_000
DIED = (
    "The notebook process ended while the cell ran. The next cell starts a "
    "new one; the variables are gone."
)


_KERNEL_ERROR_CODES: dict[int, str] = {
    int(protocol.ErrorCode.INVALID_REQUEST): "request",
    int(protocol.ErrorCode.METHOD_NOT_FOUND): "request",
    int(protocol.ErrorCode.INVALID_PARAMS): "request",
    int(protocol.ErrorCode.POLICY): "policy",
    int(protocol.ErrorCode.LIMIT): "limit",
    int(protocol.ErrorCode.GONE): "gone",
}


def _cut_item(item: dict[str, Any]) -> dict[str, Any]:
    """The runner does not trust what the supervisor of an image sends."""
    text = item.get("text")
    if isinstance(text, str) and len(text) > LIVE_TEXT:
        item = {**item, "text": text[:LIVE_TEXT]}
    return item


@dataclass
class CellResult:
    status: str  # ok, error, stopped, killed, timeout or died
    outputs: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, Any] | None = None
    note: str | None = None
    reads: tuple[str, ...] = ()  # the collections the cell read (the guard)


@dataclass
class _Cell:
    id: str
    ident: int
    done: asyncio.Future[CellResult]
    started: bool = False


def _plain(text: str) -> str:
    """A line of a log without control characters: an escape sequence or a
    line end from a cell must not forge or hide a line where it is shown.
    A control character becomes its escape (`\\x1b`, `\\n`)."""
    return "".join(
        char
        if char == " " or (char.isprintable() and ord(char) != 127)
        else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


class Bridge:
    def __init__(
        self,
        channel: Channel,
        *,
        on_stop: StopHandler,
        max_message: int = protocol.MAX_MESSAGE,
        cancel_grace: float = 3.0,
        scrub: Scrubber | None = None,
        on_kernel_stop: KernelStopHandler | None = None,
    ) -> None:
        self._on_kernel_stop = on_kernel_stop
        self._channel = channel
        self._scrub = scrub  # keeps the login out of what is kept
        self._on_stop = on_stop
        self._max_message = max_message
        self._cancel_grace = cancel_grace
        self._ids = itertools.count(1)  # the ids of the cells it asks for
        self._ready = asyncio.Event()
        # the kernel runs another Beanie version than the panel: said in `start`
        self._refusal: ContainerError | None = None
        self._write_lock = asyncio.Lock()
        # one cell at a time for each kernel (one kernel for each notebook of
        # the person), and the live output of each
        self._cells: dict[str, _Cell] = {}
        self._lives: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        # the kernels that were opened (a run or `open_kernel`); the container
        # ends with a timeout only when the last of them times out
        self._kernels: set[str] = set()
        # (kernel, cell id) of cells whose kernel was closed while they ran:
        # the supervisor still sends their `cell.done`, which is ignored
        self._late: set[tuple[str, str]] = set()
        # ids of cell.run requests of a closed kernel: the answer may come
        self._gone: dict[int, tuple[str, str]] = {}
        self._reader: asyncio.Task[None] | None = None
        self._ended = False
        self._closing = False
        self.logs: list[dict[str, Any]] = []
        # the words of a session that could not be used (the models), kept
        # for the person after the session is over
        self.failure: str | None = None

    # -- start and stop --------------------------------------------------------

    async def start(self, timeout: float) -> None:
        """Wait for the kernel to say it is ready."""
        self._reader = asyncio.create_task(self._read())
        try:
            await asyncio.wait_for(self._ready.wait(), timeout)
        except TimeoutError:
            raise ContainerError(
                "the notebook process did not start in time",
                "engine",
                hint="Look at the log of the container; the image may be "
                "wrong or the machine too busy.",
            ) from None
        if self._refusal is not None:
            raise self._refusal

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if not self._ended:
            with contextlib.suppress(Exception):
                await self._write(
                    protocol.notification(protocol.Method.SESSION_EXIT, {})
                )
        reader = self._reader
        if reader is not None and reader is not asyncio.current_task():
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
        self._end_cells(DIED)
        with contextlib.suppress(Exception):
            await self._channel.close()

    def _end_cells(self, note: str) -> None:
        """Every cell that waits gets `died` (the session is over)."""
        for cell in self._cells.values():
            if not cell.done.done():
                cell.done.set_result(CellResult("died", note=note))

    # -- cells -----------------------------------------------------------------

    def open_kernel(self, kernel: str = MAIN) -> None:
        """The kernel exists for this bridge (the notebook was started): a
        timeout of its cell ends the kernel, and the container only when it
        was the last one."""
        self._kernels.add(kernel)

    async def close_kernel(self, kernel: str) -> None:
        """End one kernel (its notebook was closed or restarted); the others
        and the container go on. A cell of it that waits gets `died`."""
        self._kernels.discard(kernel)
        cell = self._cells.get(kernel)
        if cell is not None and not cell.done.done():
            if cell.started:
                self._late.add((kernel, cell.id))  # its done is still to come
            else:
                # unanswered: a refusal is followed by no done, a start by one
                self._gone[cell.ident] = (kernel, cell.id)
            cell.done.set_result(CellResult("died", note=DIED))
        if not self._ended:
            await self._write(
                protocol.notification(
                    protocol.Method.KERNEL_CLOSE, self._named(kernel, {})
                )
            )

    @staticmethod
    def _named(kernel: str, params: dict[str, Any]) -> dict[str, Any]:
        """The params of a message for a kernel: the main kernel is the one
        without a name, as it always was."""
        return params if kernel == MAIN else {**params, "kernel": kernel}

    async def run(
        self,
        cell_id: str,
        code: str,
        timeout: float,
        kernel: str = MAIN,
        *,
        on_started: Callable[[], None] | None = None,
        on_ended: Callable[[], None] | None = None,
    ) -> CellResult:
        if self._ended:
            raise ContainerError(
                "the notebook process ended; start it again",
                "gone",
                hint="Start the notebook again.",
            )
        if kernel in self._cells:
            raise ContainerError(
                "a cell of this notebook is running already",
                "busy",
                hint="Stop the running cell, or wait until it ends.",
            )
        loop = asyncio.get_running_loop()
        cell = _Cell(cell_id, next(self._ids), loop.create_future())
        self._cells[kernel] = cell
        self._lives[kernel] = (cell_id, [])
        self.open_kernel(kernel)
        if on_started is not None:
            on_started()
        try:
            try:
                await self._write(
                    protocol.request(
                        cell.ident,
                        protocol.Method.CELL_RUN,
                        self._named(kernel, {"id": cell_id, "code": code}),
                    )
                )
            except protocol.ProtocolError as error:
                raise ContainerError(
                    "the cell is too big to send to the notebook process",
                    "request",
                    hint="Split it in smaller cells.",
                ) from error
            try:
                return await asyncio.wait_for(
                    asyncio.shield(cell.done), timeout
                )
            except TimeoutError:
                return await self._timed_out(cell, kernel, timeout)
            except asyncio.CancelledError:
                if not cell.done.done():
                    if cell.started:
                        self._late.add((kernel, cell.id))
                    else:
                        self._gone[cell.ident] = (kernel, cell.id)
                    try:
                        await self.cancel(kernel)
                    except Exception as error:
                        log.warning(
                            "cancel notification failed during run cancellation: %s",
                            error,
                        )
                raise
        finally:
            if self._cells.get(kernel) is cell:
                del self._cells[kernel]
            if on_ended is not None:
                on_ended()

    async def _timed_out(
        self, cell: _Cell, kernel: str, timeout: float
    ) -> CellResult:
        await self.cancel(kernel)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(
                asyncio.shield(cell.done), self._cancel_grace
            )
        if self._kernels - {kernel}:
            # other notebooks of the person live in this container: only this
            # kernel ends
            await self.close_kernel(kernel)
            if self._on_kernel_stop is not None:
                await self._on_kernel_stop(kernel, "timeout")
        else:
            await self._on_stop("timeout")
        return CellResult(
            "timeout",
            note=f"The cell took longer than {timeout:g} seconds, so the "
            "notebook process was ended. The next cell starts a new one; "
            "the variables are gone.",
        )

    async def set_limits(self, numbers: dict[str, int]) -> None:
        """Hand the numbers of the cuts to the kernel. It is data of the
        panel: the supervisor checks it and the worker cuts at it."""
        await self._write(
            protocol.notification(
                protocol.Method.SESSION_LIMITS, {"limits": numbers}
            )
        )

    async def set_models(self, text: str) -> None:
        """Hand the description of the models to the kernel. It is data of the
        panel: the runner passes it on as it came and never reads it."""
        await self._write(
            protocol.notification(
                protocol.Method.SESSION_MODELS, {"models": text}
            )
        )

    async def set_rights(self, text: str) -> None:
        """Hand the rights profile of the role to the kernel. It is data of the
        panel: the runner passes it on as it came and never reads it."""
        await self._write(
            protocol.notification(
                protocol.Method.SESSION_RIGHTS, {"rights": text}
            )
        )

    async def set_login(self, uri: str) -> None:
        """Hand the connection string of the session to the kernel (the one
        place it is sent). It is never logged here; the kernel keeps it in the
        process that runs the cells and nowhere else."""
        await self._write(
            protocol.notification(protocol.Method.SESSION_LOGIN, {"uri": uri})
        )

    async def cancel(self, kernel: str = MAIN) -> None:
        if kernel in self._cells and not self._ended:
            await self._write(
                protocol.notification(
                    protocol.Method.CELL_CANCEL, self._named(kernel, {})
                )
            )

    def live(
        self, cell_id: str, after: int = 0, kernel: str = MAIN
    ) -> list[dict[str, Any]]:
        """The output a running cell has shown so far, from item `after`."""
        live_id, items = self._lives.get(kernel, (None, []))
        if cell_id != live_id:
            return []
        return list(items[after:])

    # -- the pipe --------------------------------------------------------------

    async def _write(self, message: dict[str, Any]) -> None:
        data = protocol.encode(message, self._max_message).rstrip(b"\n")
        async with self._write_lock:
            await self._channel.write_line(data)

    async def _read(self) -> None:
        try:
            while True:
                line = await self._channel.read_line()
                if line is None:
                    await self._finish("died", DIED)
                    return
                message = protocol.decode(line, self._max_message)
                protocol.check_from_kernel(message)
                await self._route(message)
        except protocol.ProtocolError as error:
            await self._finish(
                "protocol",
                "The notebook process broke the protocol and was ended: "
                f"{error}. The next cell starts a new one.",
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:  # the reader must never die silently
            log.exception("the notebook process could not be read")
            await self._finish(
                "error",
                f"The notebook process could not be read ({type(error).__name__}) "
                "and was ended. The next cell starts a new one.",
            )

    async def _finish(self, reason: str, note: str) -> None:
        """The session is over: the cell that waits gets `died`."""
        if self._ended:
            return
        self._ended = True
        if not self._ready.is_set() and self._refusal is None:
            self._refusal = self._start_failure(reason, note)
        self._end_cells(note)
        try:
            if not self._closing:
                await self._on_stop(reason)
        finally:
            self._ready.set()

    @staticmethod
    def _start_failure(reason: str, note: str) -> ContainerError:
        """Turn an early shutdown before `ready` into a `ContainerError` for `start`."""
        if reason == "died":
            return ContainerError(
                "the notebook process ended before it was ready",
                "gone",
                hint="Look at the log of the container; the image may be "
                "wrong or it exited on start.",
            )
        if reason == "protocol":
            return ContainerError(
                note,
                "protocol",
                hint="Use a notebook image built with the same Beanie "
                "version as the panel.",
            )
        return ContainerError(
            note,
            "engine",
            hint="Look at the log of the container; the image may be "
            "wrong or the machine too busy.",
        )

    def _refuse_other_version(self, params: dict[str, Any]) -> None:
        """A kernel running another Beanie version is refused in `start` with
        the way out."""
        version = params.get("version")
        if isinstance(version, str) and version == beanie.__version__:
            return
        shown = version if isinstance(version, str) else "unknown"
        self._refusal = ContainerError(
            "the notebook container runs another Beanie version than the panel",
            "protocol",
            hint=f"The panel runs Beanie {beanie.__version__}, this container "
            f"runs {shown}. Rebuild the image with the same Beanie version as "
            "the panel.",
        )

    async def _route(self, message: protocol.Message) -> None:
        method = message.method
        if message.kind in ("response", "error"):
            await self._answer_of_kernel(message)
        elif method == protocol.Method.READY:
            self._refuse_other_version(message.params)
            self._ready.set()
        elif method == protocol.Method.LOG:
            text = _plain(self._clean(str(message.params.get("text", ""))))[
                :LOG_TEXT
            ]
            self.logs.append(
                {
                    "level": _plain(str(message.params.get("level", "")))[:20],
                    "text": text,
                }
            )
            del self.logs[:-KEEP_LOGS]
        elif method == protocol.Method.SESSION_ERROR:
            # the kernel cannot use the session (the models could not be
            # built): its words go to the person, the session ends
            text = self._clean(str(message.params.get("text", "")))
            failure = text[:SESSION_ERROR_TEXT]
            self.failure = failure
            await self._finish("models", failure)
        elif method == protocol.Method.CELL_OUTPUT:
            item = message.params.get("item")
            kernel = self._kernel_of(message.params)
            cell = self._cells.get(kernel)
            if cell is not None and message.params.get("id") == cell.id:
                live = self._lives[kernel][1]
                if isinstance(item, dict) and len(live) < LIVE_ITEMS:
                    live.append(_cut_item(self._clean(item)))
        elif method == protocol.Method.CELL_DONE:
            kernel = self._kernel_of(message.params)
            late = (kernel, message.params.get("id"))
            if late in self._late:
                self._late.discard(late)  # the kernel was closed meanwhile
                return
            cell = self._cells.get(kernel)
            if cell is None or message.params.get("id") != cell.id:
                raise protocol.ProtocolError(
                    "cell.done for a cell that does not run",
                    hint="Restart the notebook session.",
                )
            if not cell.done.done():
                cell.done.set_result(self._result(self._clean(message.params)))

    @staticmethod
    def _kernel_of(params: dict[str, Any]) -> str:
        """The kernel a message of the supervisor names (none: main)."""
        name = params.get("kernel", MAIN)
        if not isinstance(name, str):
            raise protocol.ProtocolError(
                "a kernel is named by a text",
                hint="Use a notebook image built with the same Beanie version as the panel.",
            )
        return name

    async def _answer_of_kernel(self, message: protocol.Message) -> None:
        if message.id in self._gone:
            late = self._gone.pop(message.id)  # answer of a closed kernel
            if message.kind != "error":
                self._late.add(late)
            return
        cell = next(
            (c for c in self._cells.values() if c.ident == message.id), None
        )
        if cell is None:
            raise protocol.ProtocolError(
                f"an answer for the id {message.id!r}, which waits for none",
                hint="Restart the notebook session.",
            )
        cell.started = True
        if message.kind == "error" and message.error is not None:
            if not cell.done.done():
                raw_text = str(
                    message.error.get("message", "the cell was refused")
                )
                cleaned = _plain(str(self._clean(raw_text)))[
                    :SESSION_ERROR_TEXT
                ]
                raw_code = message.error.get("code")
                code = (
                    _KERNEL_ERROR_CODES.get(raw_code, "busy")
                    if isinstance(raw_code, int)
                    else "busy"
                )
                cell.done.set_exception(
                    ContainerError(
                        cleaned,
                        code,
                        hint="Fix the code of the cell, or wait for the running cell "
                        "to finish, and run it again.",
                    )
                )

    def _clean(self, value: Any) -> Any:
        return value if self._scrub is None else self._scrub.value(value)

    @staticmethod
    def _result(params: dict[str, Any]) -> CellResult:
        status = params.get("status")
        outputs = params.get("outputs")
        error = params.get("error")
        return CellResult(
            status
            if status in ("ok", "error", "stopped", "killed")
            else "error",
            [o for o in outputs if isinstance(o, dict)]
            if isinstance(outputs, list)
            else [],
            error if isinstance(error, dict) else None,
            reads=protocol.read_names(params.get("reads")),
        )
