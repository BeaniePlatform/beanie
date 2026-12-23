"""
Running one cell: the code of the local notebook process and of the container
worker. A cell runs with top-level await in one shared namespace;
the value of its last expression is shown. What a cell prints goes to streams
that cut and wipe the login, the error keeps only the frames of the cell.

`limits` is a `NotebookLimits` instance from `beanie.notebook._limits`.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import io
import logging
import traceback
from collections.abc import Callable
from types import CodeType
from typing import Any

from beanie.exceptions import UsageError
from beanie.notebook._kernel import values
from beanie.notebook._kernel.values import Output, cut, cut_note
from beanie.notebook._limits import LIMITS, NotebookLimits

_logger = logging.getLogger(__name__)

FILENAME = "<cell>"
FLAGS = ast.PyCF_ALLOW_TOP_LEVEL_AWAIT


class Stream(io.StringIO):
    """A stand-in for stdout or stderr that collects what is written and
    optionally streams scrubbed pieces live."""

    def __init__(
        self,
        name: str,
        sink: list[Output],
        limit: int,
        on_write: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__()
        self.name = name
        self._sink = sink
        self._limit = limit
        self._on_write = on_write
        self._used = 0  # characters of this stream that are in the sink now
        self._done = False
        self._held = ""
        self._emitted = 0

    def _emit_live(self, text: str) -> None:
        if self._on_write is None:
            return
        scrub = values.current_scrubber()
        combined = self._held + text
        self._held = ""
        if scrub is not None:
            combined = scrub.text(combined)
        room = max(self._limit - self._emitted, 0)
        if len(combined) >= room:
            piece = combined[:room]
            if scrub is not None:
                drop = scrub.partial_tail(piece)
                if drop:
                    piece = piece[: len(piece) - drop]
            self._emitted = self._limit
            piece += cut_note(self._limit)
            self._on_write(self.name, piece)
            return
        if scrub is not None:
            keep = scrub.partial_tail(combined)
            if keep:
                self._held = combined[len(combined) - keep :]
                combined = combined[: len(combined) - keep]
        if combined:
            self._emitted += len(combined)
            self._on_write(self.name, combined)

    def drain_held(self) -> None:
        """Emit any held non-secret tail at the end of a cell."""
        held, self._held = self._held, ""
        if held and self._on_write is not None and self._emitted < self._limit:
            piece = held[: max(self._limit - self._emitted, 0)]
            self._emitted += len(piece)
            self._on_write(self.name, piece)

    def write(self, text: str) -> int:
        if not isinstance(text, str):
            raise UsageError(
                f"string argument expected, got {type(text).__name__!r}",
                hint="Pass a str to stdout/stderr.write().",
            )
        if not text:
            return 0
        if self._done:
            return len(text)
        size = len(text)
        raw_text = text
        last = self._sink[-1] if self._sink else None
        merging = last is not None and last.get("name") == self.name
        scrub = values.current_scrubber()
        if scrub is not None:
            # the login is wiped BEFORE the cut, and across the end of the
            # last write too: a secret may arrive in two or three pieces.
            # The tail that is looked at again leaves the count here and is
            # counted again with the new text, so it is never counted twice.
            keep = max(scrub.longest - 1, 0)
            if merging and last is not None and keep:
                tail = last["text"][-keep:]
                last["text"] = last["text"][: len(last["text"]) - len(tail)]
                self._used -= len(tail)
                text = tail + text
            text = scrub.text(text)
        piece = text[: max(self._limit - self._used, 0)]
        self._used += len(piece)
        if self._used >= self._limit:
            self._done = True
            piece += cut_note(self._limit)
        if merging and last is not None:
            last["text"] += piece
        else:
            self._sink.append(
                {"type": "stream", "name": self.name, "text": piece}
            )
        self._emit_live(raw_text)
        return size


def compile_cell(code: str) -> tuple[CodeType, CodeType | None]:
    """The statements of a cell, and its last expression if it ends in one."""
    tree = ast.parse(code, FILENAME, "exec")
    tail: CodeType | None = None
    final = tree.body[-1] if tree.body else None
    if isinstance(final, ast.Expr):
        tree.body.pop()
        tail = compile(
            ast.Expression(final.value),
            FILENAME,
            "eval",
            flags=FLAGS,
            dont_inherit=True,
        )
    body = compile(tree, FILENAME, "exec", flags=FLAGS, dont_inherit=True)
    return body, tail


async def evaluate(code: CodeType, namespace: dict[str, Any]) -> Any:
    result = eval(code, namespace)
    if code.co_flags & inspect.CO_COROUTINE:
        result = await result
    return result


def _safe_str(error: BaseException) -> str:
    try:
        return str(error)
    except Exception as str_error:
        _logger.warning(
            "cell error __str__ failed: %s", type(str_error).__name__
        )
        return f"<{type(error).__name__}: str failed: {str_error}>"


def failure(
    error: BaseException, limits: NotebookLimits = LIMITS
) -> dict[str, str]:
    """The error of a cell, with the frames of the cell and no more."""
    message = _safe_str(error)
    trace = error.__traceback__
    while trace is not None and trace.tb_frame.f_code.co_filename != FILENAME:
        trace = trace.tb_next
    try:
        if isinstance(error, SyntaxError) or trace is None:
            lines = traceback.format_exception_only(type(error), error)
        else:
            lines = traceback.format_exception(type(error), error, trace)
        rendered = "".join(lines)
    except Exception as trace_error:
        _logger.warning(
            "cell traceback formatting failed: %s", type(trace_error).__name__
        )
        rendered = f"{type(error).__name__}: {message}\n"
    return {
        "name": type(error).__name__,
        "message": cut(message, limits.max_error_message),
        "trace": cut(rendered, limits.max_text),
    }


async def run_cell(
    code: str,
    namespace: dict[str, Any],
    sink: list[Output],
    limits: NotebookLimits = LIMITS,
    outputs_for: Callable[[Any, Any], list[Output]] = values.outputs_for,
    on_write: Callable[[str, str], None] | None = None,
) -> dict[str, str] | None:
    """Run one cell into `sink`. Returns its error, if it had one."""
    stdout = Stream("stdout", sink, limits.max_stream, on_write=on_write)
    stderr = Stream("stderr", sink, limits.max_stream, on_write=on_write)
    try:
        body, tail = compile_cell(code)
        with (
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            await evaluate(body, namespace)
            value = await evaluate(tail, namespace) if tail else None
        sink.extend(outputs_for(value, limits))
    except asyncio.CancelledError:
        raise
    except BaseException as error:
        return failure(error, limits)
    finally:
        stdout.drain_held()
        stderr.drain_held()
    return None
