"""
Notebooks: cells of Python that run in a process of their own.

Each notebook has one child process, started when its first cell runs and
ended by Stop, Restart, an idle hour or the end of the panel. The panel talks
to it in JSON lines (see `notebook_runner`). What comes back is checked and
cut to a known shape here, and it is only ever drawn by the templates, so the
code of a cell cannot put markup into a page.

Nothing here limits what a cell may do. The process gets only a few
environment variables (the connection, and what Python needs), but it runs
as the same user as the panel, on the same machine.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import secrets
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from markupsafe import Markup
from pymongo import AsyncMongoClient

from beanie import charts
from beanie._cells import CELL_KINDS
from beanie._env_names import EnvName
from beanie._numbers import number_of
from beanie._odm.utils.error_text import with_hint
from beanie.charts import Chart
from beanie.exceptions import ChartError
from beanie.exceptions._admin import (
    CellNotFoundError,
    NotebookBusyError,
    NotebookError,
)
from beanie.notebook._container.login import (
    check_login as check_login_with,
)
from beanie.notebook._kernel.scrub import for_uri as scrubber_for
from beanie.notebook._kernel.values import cut, cut_inline
from beanie.notebook._limits import (
    ENV_NAME,
    LIMITS,
    NotebookLimits,
    limits_to_env,
)
from beanie.platform.admin._notebook_outputs import OutputPolicy, limit_reason
from beanie.platform.admin._notebook_store import NotebookStore, StoredSummary
from beanie.platform.admin._numbers import plain_number

RUNNER = "beanie.platform.admin._notebook_runner"
MAX_LINE = 8_000_000
log = logging.getLogger("beanie.platform.admin.notebook")
TABLE_MIME = "application/vnd.beanie.table+json"
CHART_MIME = "application/vnd.beanie.chart+json"
FORMAT_VERSION = 1
# The first cell of an export: it sets the notebook up outside the panel.
# Told by the structure of its code (the comments and the spacing do not
# count), never by a label of the file.
SETUP_SOURCE = (
    "# Set up the notebook. BEANIE_NOTEBOOK_URI is the address of the database;\n"
    "# BEANIE_NOTEBOOK_MODELS names the modules with your models (comma separated).\n"
    "from beanie.notebook import setup\n"
    "\n"
    "nb = await setup()\n"
    "client, db, chart = nb.client, nb.db, nb.chart"
)
# the first cell of every export made so far: told by its text, never by a label
EXPORT_NOTE = (
    "Exported from the Beanie admin. The cells use `db`, `agg`, `chart` "
    "and your models, which the admin made ready for them. Outside the "
    "admin you need to make them yourself."
)
START_SECONDS = 60.0
GRACE_SECONDS = 3.0
KEEP_ENV = (
    "PATH",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "VIRTUAL_ENV",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)


async def check_login(uri: str) -> str | None:
    """Ask the server what the notebook login may do: None when it can only
    read, else the reason. A server that cannot be asked is a reason too."""
    return await check_login_with(uri, AsyncMongoClient)


def notebook_modules(catalog: Any) -> list[str]:
    """The modules of the models, which the notebook process imports."""
    names: list[str] = []
    skipped: list[str] = []
    for view in catalog.views.values():
        name = view.model.__module__
        if name == "__main__":
            model_name = view.model.__name__
            if model_name not in skipped:
                skipped.append(model_name)
        elif name not in names:
            names.append(name)
    if skipped:
        log.warning(
            "Skipping notebook model(s) defined in __main__ (%s): "
            "the notebook process cannot import __main__; move models to an "
            "importable module.",
            ", ".join(skipped),
        )
    return names


def child_env(
    dsn: str,
    database: str | None,
    modules: list[str],
    limits: NotebookLimits = LIMITS,
    *,
    encryption_key: str | None = None,
) -> dict[str, str]:
    """The only environment the notebook process gets."""
    env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["BEANIE_NOTEBOOK_DSN"] = dsn
    env["BEANIE_NOTEBOOK_DATABASE"] = database or ""
    env["BEANIE_NOTEBOOK_MODELS"] = ",".join(modules)
    env[ENV_NAME] = limits_to_env(limits)
    resolved_key = (
        encryption_key
        if encryption_key is not None
        else (os.environ.get(EnvName.KEYS, "").strip() or None)
    )
    if resolved_key:
        env[EnvName.KEYS] = resolved_key
    return env


def text_of(value: Any, size: int, *, inline: bool = False) -> str:
    """A text of the process cut at `size`, and marked when it is cut."""
    if not isinstance(value, str):
        return ""
    return cut_inline(value, size) if inline else cut(value, size)


def clean_cell(raw: Any, limits: NotebookLimits) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    return {
        # a class name of the page: only the words the kernel uses
        "kind": kind
        if isinstance(kind, str) and kind in CELL_KINDS
        else "neutral",
        "text": text_of(raw.get("text"), limits.max_cell_value, inline=True),
        "full": text_of(raw.get("full"), limits.max_cell_value, inline=True),
    }


def clean_table(
    raw: dict[str, Any], limits: NotebookLimits
) -> dict[str, Any] | None:
    raw_columns = raw.get("columns")
    raw_rows = raw.get("rows")
    if not isinstance(raw_columns, list) or not isinstance(raw_rows, list):
        return None
    columns = [
        text_of(c, limits.max_column_name, inline=True)
        for c in raw_columns[: limits.max_columns]
    ]
    rows = []
    for line in raw_rows[: limits.max_rows]:
        if not isinstance(line, list):
            return None
        cells = [clean_cell(c, limits) for c in line[: len(columns)]]
        if any(c is None for c in cells):
            return None
        rows.append(cells)
    total = raw.get("total")
    valid_total = (
        isinstance(total, int)
        and not isinstance(total, bool)
        and total >= len(rows)
    )
    return {
        "type": "table",
        "columns": columns,
        "rows": rows,
        "total": total if valid_total else len(rows),
        "truncated": bool(raw.get("truncated")),
        "source": text_of(
            raw.get("source"), limits.max_source_name, inline=True
        ),
    }


def cannot_draw(what: str, error: ChartError) -> str:
    """What a page says in the place of a chart that the engine refuses."""
    return f"The {what} cannot be drawn: {error}"


_CHART_OPTIONS: dict[str, frozenset[str]] = {
    "bar": frozenset(
        {
            "color",
            "accent",
            "stack",
            "title",
            "subtitle",
            "reference",
            "width",
            "height",
        }
    ),
    "line": frozenset(
        {
            "color",
            "accent",
            "title",
            "subtitle",
            "reference",
            "highlight",
            "point_size",
            "width",
            "height",
        }
    ),
    "hist": frozenset(
        {
            "bins",
            "accent",
            "title",
            "subtitle",
            "reference",
            "width",
            "height",
        }
    ),
}


def drawn(
    kind: str,
    columns: dict[str, list[Any]],
    x: str,
    y: str | list[str] | None,
    options: dict[str, Any],
) -> Chart:
    """The chart of a cell output, drawn by the one `beanie.charts` engine."""
    if kind == "hist":
        return charts.histogram(columns, x, **options)
    if y is None:
        raise ChartError(
            "a bar or line chart requires a y column",
            hint="Pass y as a column name or list of column names.",
        )
    draw = charts.line if kind == "line" else charts.bar
    return draw(columns, x, y, **options)


def clean_chart(
    raw: dict[str, Any], limits: NotebookLimits
) -> dict[str, Any] | None:
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in _CHART_OPTIONS:
        return None
    columns_raw = raw.get("columns")
    x = raw.get("x")
    y = raw.get("y")
    options_raw = raw.get("options", {})
    if not isinstance(columns_raw, dict) or not isinstance(x, str):
        return None
    if not all(
        isinstance(k, str) and isinstance(v, list)
        for k, v in columns_raw.items()
    ):
        return None
    if kind != "hist":
        valid_y = isinstance(y, str) or (
            isinstance(y, list) and all(isinstance(n, str) for n in y)
        )
        if not valid_y:
            return None
    else:
        y = None
    if not isinstance(options_raw, dict):
        return None
    allowed = _CHART_OPTIONS[kind]
    if any(not isinstance(k, str) or k not in allowed for k in options_raw):
        return None
    options = {k: v for k, v in options_raw.items() if v is not None}
    columns = {
        k: [None if isinstance(v, float) and math.isnan(v) else v for v in col]
        for k, col in columns_raw.items()
    }
    try:
        drawn(kind, columns, x, y, options)
    except ChartError as error:
        # the engine refuses it: the cell shows why, in the place of the chart
        return {
            "type": "text",
            "text": text_of(cannot_draw("chart", error), limits.max_text),
        }
    result: dict[str, Any] = {
        "type": "chart",
        "kind": kind,
        "x": x,
        "columns": columns,
        "options": options,
    }
    if y is not None:
        result["y"] = y
    return result


def chart_html(out: dict[str, Any], cell_id: str, index: int) -> Markup:
    """The figure of a chart output for a page. Every chart of a page needs
    an id of its own: the cell and the place of the output give it."""
    figure_id = (
        "nb-"
        + hashlib.blake2s(
            f"{cell_id}/{index}".encode(), digest_size=8
        ).hexdigest()
    )
    chart = drawn(
        out["kind"],
        out["columns"],
        out["x"],
        out.get("y"),
        out.get("options", {}),
    )
    return Markup(chart.html(id=figure_id))


def clean_outputs(raw: Any, limits: NotebookLimits) -> list[dict[str, Any]]:
    """What the process said it showed, cut to the shapes the panel draws."""
    kept: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        shown: dict[str, Any] | None = None
        if kind == "stream":
            name = "stderr" if item.get("name") == "stderr" else "stdout"
            shown = {
                "type": "stream",
                "name": name,
                "text": text_of(
                    item.get("text"),
                    limits.max_stream + limits.max_stream_slack,
                ),
            }
        elif kind == "text":
            shown = {
                "type": "text",
                "text": text_of(item.get("text"), limits.max_text),
            }
        elif kind == "table":
            shown = clean_table(item, limits)
        elif kind == "chart":
            shown = clean_chart(item, limits)
        if shown is not None:
            kept.append(shown)
    return kept


def clean_error(raw: Any, limits: NotebookLimits) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    return {
        "name": text_of(raw.get("name"), limits.max_error_name, inline=True),
        "message": text_of(raw.get("message"), limits.max_error_message),
        "trace": text_of(raw.get("trace"), limits.max_text),
    }


@dataclass
class Result:
    """The end of one run of a cell."""

    status: str  # ok, error, stopped, timeout or died
    outputs: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, str] | None = None
    note: str | None = None  # something the person should know
    reads: tuple[str, ...] = ()  # the collections the cell read


class ProcessLike(Protocol):
    """What a notebook needs of the thing that runs its cells: a child
    process of the panel (`NotebookProcess`) or a container."""

    models: list[str]
    # the process tells which collections a cell read (a guarded process)
    reads_known: bool

    @property
    def alive(self) -> bool: ...

    async def start(self) -> None: ...

    async def run(self, cell_id: str, code: str, timeout: float) -> Result: ...

    async def send(self, message: dict[str, Any]) -> None: ...

    async def kill(self) -> None: ...


class NotebookProcess:
    """One notebook process and the way to talk to it."""

    # a plain child process: nothing guards what a cell reads, so the panel
    # cannot tell which collections it read
    reads_known = False

    def __init__(
        self,
        dsn: str,
        database: str | None,
        modules: list[str],
        *,
        limits: NotebookLimits = LIMITS,
        login_check: Callable[[str], Awaitable[str | None]] | None = None,
        runner: str = RUNNER,
        max_line: int = MAX_LINE,
        start_seconds: float = START_SECONDS,
        encryption_key: str | None = None,
    ) -> None:
        self._limits = limits
        resolved_key = (
            encryption_key
            if encryption_key is not None
            else (os.environ.get(EnvName.KEYS, "").strip() or None)
        )
        self._env = child_env(
            dsn, database, modules, limits, encryption_key=resolved_key
        )
        self._dsn = dsn  # a secret: only for the check and the scrub
        self._login_check = login_check or check_login
        self._runner = runner
        self._max_line = max_line
        self._start_seconds = start_seconds
        self._scrub = scrubber_for(
            dsn, extra=(resolved_key,) if resolved_key else ()
        )
        self._proc: asyncio.subprocess.Process | None = None
        self._inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._pump: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail = bytearray()
        self._starting = False
        self._stop_asked = False
        self.models: list[str] = []

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def _read_stderr(self, proc: asyncio.subprocess.Process) -> None:
        stderr = proc.stderr
        limit = self._limits.max_failed_message
        while stderr is not None and (chunk := await stderr.read(4096)):
            self._stderr_tail.extend(chunk)
            if len(self._stderr_tail) > limit:
                del self._stderr_tail[:-limit]

    def _stderr_text(self) -> str:
        raw = self._stderr_tail.decode("utf-8", errors="replace").strip()
        return self._scrub.text(raw) if raw else ""

    async def start(self) -> None:
        self._starting = True
        self._stop_asked = False
        try:
            # asked at EVERY start of a process, so a login that was changed on
            # the server stops working at once (same rule as the container)
            problem = await self._login_check(self._dsn)
            if self._stop_asked:
                raise NotebookError(
                    "the notebook was stopped while it started",
                    hint="Start the notebook again.",
                )
            if problem is not None:
                raise NotebookError(
                    "the notebook login is not safe: "
                    + self._scrub.text(problem),
                    "login",
                    hint="Fix the connection string of the notebook login.",
                )
            kwargs: dict[str, Any] = {}
            if sys.platform == "win32":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            self._inbox = asyncio.Queue()
            self._stderr_tail = bytearray()
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    self._runner,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=self._env,
                    limit=self._max_line,
                    **kwargs,
                )
            except NotImplementedError as error:
                raise NotebookError(
                    "local notebook processes are not supported on this event loop",
                    hint="On Windows, start uvicorn without --reload/--workers "
                    "(ProactorEventLoop) or switch to notebook container mode.",
                ) from error
            except OSError as error:
                raise NotebookError(
                    f"the notebook process could not be started: {error}",
                    hint="Check that Python can spawn child processes, or use "
                    "notebook container mode.",
                ) from error
            self._pump = asyncio.create_task(self._read(self._proc))
            stderr_task = asyncio.create_task(self._read_stderr(self._proc))
            self._stderr_task = stderr_task
            try:
                first = await asyncio.wait_for(
                    self._inbox.get(), self._start_seconds
                )
            except TimeoutError:
                await self.kill()
                raise NotebookError(
                    "the notebook process did not start in time",
                    hint="Open the notebook again; if it repeats, check that the runner or engine runs.",
                ) from None
            if first is None or first.get("type") == "oversized":
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(stderr_task), 0.5)
                detail = self._stderr_text()
                await self.kill()
                message = (
                    f"the notebook process could not start: {detail}"
                    if detail
                    else "the notebook process could not start"
                )
                raise NotebookError(
                    message,
                    hint="Look at the runner or the engine log, then open the notebook again.",
                )
            if first.get("type") == "failed":
                await self.kill()
                raise NotebookError(
                    "the notebook could not connect or load your models: "
                    + self._scrub.text(
                        text_of(
                            first.get("error"), self._limits.max_failed_message
                        )
                    ),
                    hint="Fix the models or the connection, then open the notebook again.",
                )
            if self._stop_asked:
                await self.kill()
                raise NotebookError(
                    "the notebook was stopped while it started",
                    hint="Start the notebook again.",
                )
            names = first.get("models")
            self.models = (
                [str(n) for n in names] if isinstance(names, list) else []
            )
        finally:
            self._starting = False
            self._stop_asked = False

    @staticmethod
    async def _read_line_or_oversized(
        stdout: asyncio.StreamReader,
    ) -> tuple[bytes | None, bool]:
        try:
            return await stdout.readuntil(b"\n"), False
        except asyncio.IncompleteReadError as err:
            return err.partial or None, False
        except asyncio.LimitOverrunError as err:
            await stdout.readexactly(err.consumed)
            while True:
                try:
                    await stdout.readuntil(b"\n")
                    return None, True
                except asyncio.LimitOverrunError as more:
                    await stdout.readexactly(more.consumed)
                except asyncio.IncompleteReadError:
                    return None, True

    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        try:
            while True:
                line, oversized = await self._read_line_or_oversized(stdout)
                if oversized:
                    self._inbox.put_nowait({"type": "oversized"})
                    continue
                if not line:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    self._inbox.put_nowait(message)
        finally:
            self._inbox.put_nowait(None)

    async def send(self, message: dict[str, Any]) -> None:
        if message.get("op") == "cancel" and self._starting:
            self._stop_asked = True
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            return
        try:
            proc.stdin.write((json.dumps(message) + "\n").encode())
            await proc.stdin.drain()
        except (ConnectionError, OSError):
            return

    async def run(self, cell_id: str, code: str, timeout: float) -> Result:
        """Run a cell. The process is gone after a timeout or a crash. What
        it shows never holds the login (best effort, as in the container)."""
        result = await self._run(cell_id, code, timeout)
        return Result(
            result.status,
            self._scrub.value(result.outputs),
            self._scrub.value(result.error),
            self._scrub.value(result.note),
        )

    async def _run(self, cell_id: str, code: str, timeout: float) -> Result:
        run_id = secrets.token_hex(8)
        await self.send({"op": "run", "id": run_id, "code": code})
        try:
            async with asyncio.timeout(timeout):
                while True:
                    message = await self._inbox.get()
                    if message is None:
                        await self.kill()
                        return Result(
                            "died",
                            note="The notebook process ended while the cell "
                            "ran. The next cell starts a new one; the "
                            "variables are gone.",
                        )
                    if message.get("type") == "oversized":
                        return Result(
                            "error",
                            note=f"The cell produced more output than the "
                            f"{self._max_line:,} byte size limit, so its "
                            "output was discarded. The notebook process is "
                            "still running.",
                        )
                    if (
                        message.get("type") == "done"
                        and message.get("id") == run_id
                    ):
                        status = message.get("status")
                        return Result(
                            status
                            if status in ("ok", "error", "stopped")
                            else "error",
                            clean_outputs(
                                message.get("outputs"), self._limits
                            ),
                            clean_error(message.get("error"), self._limits),
                        )
        except TimeoutError:
            await self.kill()
            return Result(
                "timeout",
                note=f"The cell took longer than {timeout:g} seconds, so the "
                "notebook process was ended. The next cell starts a new one; "
                "the variables are gone.",
            )

    async def kill(self) -> None:
        if self._starting:
            self._stop_asked = True
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                if sys.platform == "win32":
                    proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 5)
        # A reader that gave up on a line that was too long leaves the pipe
        # open, and asyncio has no public way to close the transport of a
        # process: `_transport` is private, so it is read with a default (a
        # Python that renames it only loses this close, and the test of
        # test_notebooks.py that checks it says so).
        transport: Any = getattr(proc, "_transport", None)
        if transport is not None:
            transport.close()
        for task in (self._pump, self._stderr_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        self._pump = None
        self._stderr_task = None


@dataclass
class NotebookCell:
    id: str
    code: str = ""
    kind: str = "code"
    count: int | None = None
    status: str | None = None
    outputs: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, str] | None = None
    note: str | None = None
    # what an imported file said that we do not use: kept for the export
    metadata: dict[str, Any] = field(default_factory=dict)
    # the collections the last run read (known only to a guarded process)
    reads: tuple[str, ...] = ()
    # False when the run ended without telling what it read (timeout, crash,
    # stop) or the kernel held such data from an earlier run
    reads_known: bool = True
    # why the result is not in the store, said on the cell (None: it is, or
    # there is no result)
    unsaved: str | None = None
    # the stored copy of the notebook holds the result of this cell
    in_store: bool = False
    # why a stored result is not shown: the role can no longer read a
    # collection it came from (the store keeps it; a new run clears this)
    hidden: str | None = None
    # when the stored result was first stored (seconds); the retention counts
    # from it and a save that stores the same result does not renew it
    stored_at: float | None = None


class Notebook:
    """The cells of one notebook, and the process that runs them."""

    def __init__(
        self,
        owner: str | None,
        title: str,
        process: ProcessLike,
        timeout: float,
        limits: NotebookLimits,
        notebook_id: str | None = None,
    ) -> None:
        self._limits = limits
        self._serial = 0
        self.id = notebook_id or secrets.token_urlsafe(12)
        # the revision of the stored card this book was read at or saved as
        # (None: not stored yet); `Notebooks.save` keeps it
        self.revision: int | None = None
        self.save_lock = asyncio.Lock()
        # a save was refused because the store holds a newer revision: the
        # book is read again from the store before it is used or saved
        self.conflicted = False
        # an expiry or age-backfill write failed and must be retried on the
        # next load_owner (cleared once a save succeeds)
        self.needs_write = False
        # the person's switch: store the results of the cells (Colab "omit
        # output" is the same switch the other way)
        self.keep_output = True
        self.owner = owner
        self.title = title
        self.cells: list[NotebookCell] = []
        self.cells.append(NotebookCell(self._new_id()))
        self.metadata: dict[str, Any] = {}
        self.touched = time.monotonic()
        self._process: ProcessLike = process
        self._timeout = timeout
        self._running: str | None = None
        self._run_token = 0
        self._counter = 0
        self.stopping = False
        # the collections read since the kernel started: a variable carries
        # what it read to a later cell, so each cell is judged by all of them
        self._tainted: set[str] = set()
        # an earlier run did not report what it read and the kernel lives on
        self._blind = False

    def _forget_reads(self) -> None:
        self._tainted.clear()
        self._blind = False

    def _new_id(self) -> str:
        """The next id of a cell that no cell has (an import brings its own)."""
        used = {c.id for c in self.cells}
        while True:
            self._serial += 1
            made = f"c{self._serial}"
            if made not in used:
                return made

    @property
    def process(self) -> ProcessLike:
        return self._process

    @property
    def running(self) -> str | None:
        return self._running

    @property
    def models(self) -> list[str]:
        return self._process.models

    @property
    def started(self) -> bool:
        return self._process.alive

    def cell(self, cell_id: str) -> NotebookCell | None:
        return next((c for c in self.cells if c.id == cell_id), None)

    def add_cell(
        self, after: str | None = None, kind: str = "code"
    ) -> NotebookCell:
        if len(self.cells) >= self._limits.max_cells:
            raise NotebookError(
                f"a notebook has at most {self._limits.max_cells} cells",
                "cells",
                hint="Delete a cell, or open a new notebook.",
            )
        made = NotebookCell(
            self._new_id(), kind="text" if kind == "text" else "code"
        )
        index = len(self.cells)
        if after is not None:
            known = self.cell(after)
            if known is not None:
                index = self.cells.index(known) + 1
        self.cells.insert(index, made)
        self.touched = time.monotonic()
        return made

    def remove_cell(self, cell_id: str) -> None:
        if self._running == cell_id:
            raise NotebookBusyError(
                "this cell is running; stop it first",
                "busy",
                hint="Press the button Stop the running cell, then run it again.",
            )
        known = self.cell(cell_id)
        if known is None:
            return
        self.cells.remove(known)
        if not self.cells:
            self.cells.append(NotebookCell(self._new_id()))

    def set_code(self, cell_id: str, code: str) -> NotebookCell:
        known = self.cell(cell_id)
        if known is None:
            raise CellNotFoundError(
                "there is no such cell",
                hint="Reload the notebook: the cell may have been removed.",
            )
        if len(code) > self._limits.max_code:
            raise NotebookError(
                f"a cell holds at most {self._limits.max_code} characters",
                "code",
                hint="Split the code into two cells.",
            )
        known.code = code
        return known

    async def run(self, cell_id: str, code: str | None = None) -> NotebookCell:
        """Run a cell; its outputs replace the ones it had."""
        known = self.cell(cell_id)
        if known is None:
            raise CellNotFoundError(
                "there is no such cell",
                hint="Reload the notebook: the cell may have been removed.",
            )
        if known.kind != "code":
            raise NotebookError(
                "a text cell is written, not run",
                hint="Run a code cell, not a text cell.",
            )
        if self._running is not None:
            raise NotebookBusyError(
                "another cell of this notebook is running",
                hint="Wait for the other cell, or stop it.",
            )
        executed_code = known.code if code is None else code
        self._running = cell_id
        self._run_token += 1
        self.touched = time.monotonic()
        try:
            if not self._process.alive:
                await self._process.start()
            result = await self._process.run(
                cell_id, executed_code, self._timeout
            )
        except asyncio.CancelledError:
            await self._process.kill()
            raise
        except NotebookError as error:
            if self.stopping:
                result = Result(
                    "stopped",
                    note="The notebook process was ended while starting.",
                )
            else:
                result = Result("error", note=with_hint(error))
        finally:
            forced = self.stopping
            self._running = None
            self.stopping = False
            self.touched = time.monotonic()
        killed = forced and result.status == "died"
        if killed:
            result = Result(
                "stopped",
                note="The cell did not answer to Stop, so the notebook "
                "process was ended. The next cell starts a new one; the "
                "variables are gone.",
            )
        self._counter += 1
        known.count = self._counter
        known.status = result.status
        known.outputs = result.outputs
        known.error = result.error
        known.note = result.note
        unreported = result.status in ("timeout", "died", "stopped")
        self._tainted.update(result.reads)
        known.reads = tuple(sorted(self._tainted))
        known.reads_known = not unreported and not self._blind
        known.unsaved = None  # decided again at the next save
        known.in_store = False
        known.hidden = None
        known.stored_at = None
        if (
            result.status in ("timeout", "died")
            or killed
            or not self._process.alive
        ):
            self._counter = 0
            self._forget_reads()  # the kernel is gone with its variables
        elif unreported:
            self._blind = True
        return known

    async def stop(self) -> None:
        if self._running is None:
            return
        token = self._run_token
        self.stopping = True
        await self._process.send({"op": "cancel"})
        for _ in range(int(GRACE_SECONDS / 0.1)):
            await asyncio.sleep(0.1)
            if self._run_token != token or self._running is None:
                return
        await self._process.kill()

    async def restart(self) -> None:
        """End the process. The next run starts a new one with clean variables."""
        await self._process.kill()
        self._counter = 0
        self._forget_reads()

    async def close(self) -> None:
        await self._process.kill()
        self._forget_reads()

    def export(self) -> dict[str, Any]:
        return to_ipynb(self)


def _free_id(wanted: str, taken: set[str]) -> str:
    """An id for a cell the export adds, that no cell of the notebook has."""
    found, number = wanted, 1
    while found in taken:
        number += 1
        found = f"{wanted}-{number}"
    return found


def is_setup_source(code: str) -> bool:
    """Is this the cell of the setup, whatever its comments and spacing."""
    try:
        return ast.dump(ast.parse(code)) == ast.dump(ast.parse(SETUP_SOURCE))
    except SyntaxError:
        return False


def to_ipynb(
    notebook: Notebook,
    *,
    stored: bool = False,
    keep: Callable[[NotebookCell], bool] | None = None,
) -> dict[str, Any]:
    """The notebook as an .ipynb file (nbformat 4.5), readable by Jupyter.

    `stored=True` is the file the store keeps: no export note, no setup cell,
    no kernelspec, and no results of the cells except the results of the cells
    `keep` says yes to (the output policy)."""
    taken = {c.id for c in notebook.cells}
    cells: list[dict[str, Any]] = []
    if not stored:
        cells.append(
            {
                "cell_type": "markdown",
                "id": _free_id("note", taken),
                "metadata": {},
                "source": [EXPORT_NOTE],
            }
        )
    first = next((c for c in notebook.cells if c.kind == "code"), None)
    if not stored and (first is None or not is_setup_source(first.code)):
        cells.append(
            {
                "cell_type": "code",
                "id": _free_id("setup", taken),
                "execution_count": None,
                "metadata": {"jupyter": {"source_hidden": True}},
                "source": SETUP_SOURCE.splitlines(keepends=True),
                "outputs": [],
            }
        )
    for cell in notebook.cells:
        with_result = (not stored or (keep is not None and keep(cell))) and (
            stored or cell.hidden is None
        )
        meta = _cell_metadata(cell, stored, with_result)
        if cell.kind == "text":
            cells.append(
                {
                    "cell_type": "markdown",
                    "id": cell.id,
                    "metadata": meta,
                    "source": cell.code.splitlines(keepends=True),
                }
            )
            continue
        outputs: list[dict[str, Any]] = []
        for out in cell.outputs if with_result else []:
            made = _ipynb_output(out, cell.count)
            if made is not None:
                outputs.append(made)
        if cell.error and with_result:
            outputs.append(
                {
                    "output_type": "error",
                    "ename": cell.error["name"],
                    "evalue": cell.error["message"],
                    "traceback": cell.error["trace"].splitlines(),
                }
            )
        cells.append(
            {
                "cell_type": "code",
                "id": cell.id,
                "execution_count": cell.count if with_result else None,
                "metadata": meta,
                "source": cell.code.splitlines(keepends=True),
                "outputs": outputs,
            }
        )
    ours = dict(notebook.metadata.get("beanie") or {})
    ours.update({"format_version": FORMAT_VERSION, "title": notebook.title})
    if stored:
        ours["keep_output"] = notebook.keep_output
    return {
        "cells": cells,
        "metadata": {
            **(
                {}
                if stored
                else {
                    "kernelspec": {
                        "display_name": "Python 3",
                        "language": "python",
                        "name": "python3",
                    },
                    "language_info": {"name": "python"},
                }
            ),
            **{k: v for k, v in notebook.metadata.items() if k != "beanie"},
            "beanie": ours,
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }


def _cell_metadata(
    cell: NotebookCell, stored: bool = False, with_result: bool = True
) -> dict[str, Any]:
    meta = {k: v for k, v in cell.metadata.items() if k != "beanie"}
    ours = dict(cell.metadata.get("beanie") or {})
    ours.pop("unsaved", None)
    ours.pop("saved_at", None)
    if stored and not with_result:
        # the result is not stored: nor are the marks that describe it
        ours.pop("status", None)
        ours.pop("reads", None)
        if cell.unsaved:
            ours["unsaved"] = cell.unsaved
    elif cell.status is not None:
        ours["status"] = cell.status
        if stored and cell.reads:
            ours["reads"] = list(cell.reads)
        if stored and cell.stored_at is not None:
            ours["saved_at"] = cell.stored_at
    if ours:
        meta["beanie"] = ours
    return meta


def _lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def _ipynb_output(
    out: dict[str, Any], count: int | None
) -> dict[str, Any] | None:
    kind = out["type"]
    if kind == "stream":
        return {
            "output_type": "stream",
            "name": out["name"],
            "text": _lines(out["text"]),
        }
    data: dict[str, Any]
    if kind == "text":
        data = {"text/plain": _lines(out["text"])}
    elif kind == "table":
        plain = "\n".join(
            "\t".join(c["text"] for c in line) for line in out["rows"]
        )
        data = {
            TABLE_MIME: {k: v for k, v in out.items() if k != "type"},
            "text/plain": _lines("\t".join(out["columns"]) + "\n" + plain),
        }
    elif kind == "chart":
        title = str(out.get("options", {}).get("title") or "")
        columns = out["columns"]
        col_x = columns.get(out["x"], [])
        y_name = out.get("y")
        if isinstance(y_name, str) and y_name in columns:
            pairs = "\n".join(
                f"{label}: {'gap' if value is None else plain_number(value) if isinstance(value, int | float) else value}"
                for label, value in zip(col_x, columns[y_name], strict=False)
            )
        else:
            pairs = ", ".join(str(v) for v in col_x)
        payload: dict[str, Any] = {
            "kind": out["kind"],
            "x": out["x"],
            "columns": columns,
            "options": out.get("options", {}),
        }
        if y_name is not None:
            payload["y"] = y_name
        data = {
            CHART_MIME: payload,
            "text/plain": _lines(f"[{out['kind']} chart] {title}\n{pairs}"),
        }
    elif kind == "image":
        data = {out["mime"]: out["data"]}
    else:
        return None
    return {
        "output_type": "execute_result",
        "execution_count": count,
        "data": data,
        "metadata": {},
    }


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _names(value: Any) -> tuple[str, ...]:
    """The collection names of a stored mark; anything else is nothing."""
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))[:200]


def _read_stored(stored: Any, limits: NotebookLimits) -> Any:
    from beanie.platform.admin._notebook_ipynb import read_ipynb

    return read_ipynb(json.dumps(stored.ipynb), limits)


class NotebookShelf:
    """In-memory shelf and store coordination for a panel's notebooks."""

    def __init__(
        self,
        process_factory: Callable[[str | None], ProcessLike],
        *,
        timeout: float = 600.0,
        idle: float = 1800.0,
        limits: NotebookLimits = LIMITS,
        store: NotebookStore | None = None,
        policy: OutputPolicy | None = None,
        retention_days: int | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._process_factory = process_factory
        self._limits = limits
        self._policy = policy
        self._retention = retention_days
        self._clock = clock
        self._store = store.with_limits(limits) if store is not None else None
        self._load_locks: dict[str | None, asyncio.Lock] = {}
        # stored notebooks that could not be read, by owner: they are listed
        # so the person can delete them
        self._broken: dict[str | None, list[StoredSummary]] = {}
        self._timeout = timeout
        self._idle = idle
        self._books: dict[str, Notebook] = {}

    def _new_process(self, owner: str | None) -> ProcessLike:
        return self._process_factory(owner)

    def _adopt(self, book: Notebook) -> None:
        """A book was made: the kind of notebooks may tell its process."""

    def create(self, owner: str | None, title: str = "") -> Notebook:
        return self._make(owner, title, self._new_process(owner))

    def import_ipynb(
        self, owner: str | None, raw: str | bytes
    ) -> tuple[Notebook, Any]:
        """A notebook made from an .ipynb file, and what the import did."""
        from beanie.platform.admin._notebook_ipynb import read_ipynb

        got = read_ipynb(raw, self._limits)
        book = self.create(owner, got.title)
        book.cells = got.cells
        book.metadata = got.metadata
        return book, got.report

    def _make(
        self,
        owner: str | None,
        title: str,
        process: ProcessLike,
        notebook_id: str | None = None,
        *,
        enforce_limit: bool = True,
    ) -> Notebook:
        mine = [b for b in self._books.values() if b.owner == owner]
        if enforce_limit and len(mine) >= self._limits.max_notebooks:
            raise NotebookError(
                f"you can have {self._limits.max_notebooks} notebooks; "
                "delete one first",
                "notebooks",
                hint="Delete a notebook first.",
            )
        book = Notebook(
            owner,
            cut_inline(title.strip(), self._limits.max_notebook_title)
            or f"Notebook {len(mine) + 1}",
            process,
            self._timeout,
            self._limits,
            notebook_id,
        )
        self._books[book.id] = book
        self._adopt(book)
        return book

    def broken(self, owner: str | None) -> list[StoredSummary]:
        """The stored notebooks of a person that cannot be read."""
        return list(self._broken.get(owner, []))

    async def state(self, owner: str | None) -> dict[str, Any] | None:
        """Runner state for this owner (only container notebooks have a runner)."""
        return None

    async def load_owner(self, owner: str | None) -> None:
        """Bring the notebooks of a person in step with the store. A stored
        notebook this process does not hold is read and gets a new, unstarted
        kernel; a book that was refused as `conflict` is read again (its
        kernel stays); one that cannot be read is listed in `broken` and
        never stops the others. Called before the notebooks of a person are
        shown, so a notebook made in another process is seen too."""
        if self._store is None:
            return
        lock = self._load_locks.setdefault(owner, asyncio.Lock())
        async with lock:
            broken: list[StoredSummary] = []
            for item in await self._store.list_of(owner):
                have = self._books.get(item.id)
                if have is not None and not have.conflicted:
                    if self._expire(have.cells) or have.needs_write:
                        await self._save_expired(have)
                    continue
                try:
                    stored = await self._store.load(owner, item.id)
                    if stored is None:
                        continue
                    got = _read_stored(stored, self._limits)
                except NotebookError:
                    broken.append(item)
                    continue
                for cell in got.cells:
                    marks = cell.metadata.get("beanie")
                    if isinstance(marks, dict):
                        cell.status = _text_or_none(marks.get("status"))
                        cell.reads = _names(marks.get("reads"))
                        cell.unsaved = _text_or_none(marks.get("unsaved"))
                        cell.stored_at = number_of(marks.get("saved_at"))
                    cell.in_store = bool(cell.outputs or cell.error)
                expired = self._expire(got.cells)
                keep = (stored.ipynb.get("metadata") or {}).get("beanie") or {}
                switch = keep.get("keep_output", True) is not False
                if have is not None:
                    have.keep_output = switch
                    have.cells = got.cells or have.cells
                    have.metadata = got.metadata
                    have.title = stored.title
                    have.revision = stored.revision
                    have.conflicted = False
                    have.needs_write = False
                    if expired:
                        await self._save_expired(have)
                    continue
                book = self._make(
                    owner,
                    stored.title,
                    self._new_process(owner),
                    stored.id,
                    enforce_limit=False,
                )
                book.cells = got.cells or book.cells
                book.metadata = got.metadata
                book.revision = stored.revision
                book.keep_output = switch
                if expired:
                    await self._save_expired(book)
            self._broken[owner] = broken

    def _expire(self, cells: list[NotebookCell]) -> bool:
        """Remove the stored result of a cell older than the retention, and
        say so on the cell. A result with no usable age (none, or one that
        lies in the future) starts its age now. True when the file must be
        written again: a result was removed or an age was given."""
        if self._retention is None:
            return False
        now = self._clock()
        removed = False
        for cell in cells:
            if not cell.in_store:
                continue
            if cell.stored_at is None or cell.stored_at > now:
                cell.stored_at = now
                removed = True
            elif now - cell.stored_at > self._retention * 86400:
                cell.outputs = []
                cell.error = None
                cell.status = None
                cell.count = None
                cell.in_store = False
                cell.stored_at = None
                cell.unsaved = (
                    f"result removed: it was older than {self._retention} "
                    "days (output_retention_days)"
                )
                removed = True
        return removed

    async def _save_expired(self, book: Notebook) -> None:
        """Write the notebook without the results that were removed (the
        cells say why meanwhile, so a failed write loses nothing and is
        retried on the next load_owner)."""
        book.needs_write = True
        with contextlib.suppress(NotebookError):
            await self.save(book)

    def _decide(self, book: Notebook) -> None:
        """Say on each cell whether its result goes to the store (and why
        not, in words). A result that is already stored and no longer may be
        is dropped from the store with the next save."""
        for cell in book.cells:
            if cell.kind != "code":
                cell.unsaved = None
                continue
            if cell.status is None:
                continue  # never run, or the reason was stored with the cell
            reason = (
                "result not saved: this panel keeps no results"
                if self._policy is None
                else self._policy.reason(
                    keep=book.keep_output,
                    reads_known=book.process.reads_known,
                    reads=cell.reads,
                    reported=cell.reads_known,
                )
            )
            cell.unsaved = reason
            if reason is not None:
                cell.stored_at = None
            elif cell.stored_at is None:
                cell.stored_at = self._clock()

    @staticmethod
    def hide_unreadable(
        book: Notebook, can_read: Callable[[str], bool]
    ) -> None:
        """Hide the stored result of each cell that came from a collection
        the person may no longer read (the store keeps it, the page and the
        export do not show it). Called when a notebook is opened, with the
        rights of the person now."""
        for cell in book.cells:
            lost = next((n for n in cell.reads if not can_read(n)), None)
            cell.hidden = (
                None
                if lost is None or not cell.in_store
                else f"result hidden: your role cannot read {lost} any "
                "more; run the cell again"
            )

    @staticmethod
    def _kept(cell: NotebookCell) -> bool:
        return (
            cell.kind == "code"
            and cell.status is not None
            and cell.unsaved is None
        )

    async def _write(self, store: NotebookStore, book: Notebook) -> Any:
        """One write of the document. A result that does not fit is not
        stored and says so on its cell; the results already stored stay and
        so does all the code (a notebook whose code alone is too big is
        refused with the limit named)."""
        try:
            return await store.save(
                book.owner,
                book.id,
                book.title,
                to_ipynb(book, stored=True, keep=self._kept),
                revision=book.revision,
            )
        except NotebookError as error:
            if error.beanie_code != "notebook_size":
                raise
            fresh = [c for c in book.cells if self._kept(c) and not c.in_store]
            if not fresh:
                raise
            for cell in fresh:
                cell.unsaved = limit_reason(self._limits.max_file_compressed)
            return await store.save(
                book.owner,
                book.id,
                book.title,
                to_ipynb(book, stored=True, keep=self._kept),
                revision=book.revision,
            )

    async def save(self, book: Notebook) -> None:
        """Write the notebook to the store (nothing happens without one).
        One save of a book at a time; a change made elsewhere since this
        book was read is told as `conflict`, never overwritten, and the book
        is read again at the next `load_owner`. A new notebook whose first
        save fails is not kept (it would count toward the limit and be lost
        at the next restart)."""
        if self._store is None:
            return
        async with book.save_lock:
            self._decide(book)
            try:
                saved = await self._write(self._store, book)
            except NotebookError as error:
                if error.beanie_code == "conflict":
                    book.conflicted = True
                elif book.revision is None:
                    self._books.pop(book.id, None)
                    await book.close()
                raise
            book.revision = saved.revision
            book.needs_write = False
            for cell in book.cells:
                cell.in_store = self._kept(cell)

    async def open(self) -> None:
        """The panel starts (a container runner is told here)."""

    async def end_session(self, owner: str | None) -> None:
        """A person signed out (their containers end here)."""

    def find(self, owner: str | None, notebook_id: str) -> Notebook | None:
        book = self._books.get(notebook_id)
        return book if book is not None and book.owner == owner else None

    def of(self, owner: str | None) -> list[Notebook]:
        return [b for b in self._books.values() if b.owner == owner]

    async def delete(self, owner: str | None, notebook_id: str) -> None:
        """Delete a notebook of a person: from the store first (a failure
        leaves the notebook where it is, never half deleted), then from the
        memory with its kernel. A stored notebook that cannot be read is
        deleted by its id."""
        book = self.find(owner, notebook_id)
        unreadable = [
            item
            for item in self._broken.get(owner, [])
            if item.id == notebook_id
        ]
        if book is None and not unreadable:
            return
        if self._store is not None:
            await self._store.delete(owner, notebook_id)
        if unreadable:
            self._broken[owner] = [
                item for item in self._broken[owner] if item.id != notebook_id
            ]
        if book is not None:
            del self._books[notebook_id]
            await book.close()

    async def reap(self) -> None:
        """End processes of idle notebooks and evict stored idle notebooks."""
        now = time.monotonic()
        for book in list(self._books.values()):
            idle = now - book.touched > self._idle
            if not idle or book.running is not None:
                continue
            if self._store is not None and book.revision is not None:
                self._books.pop(book.id, None)
                if book.started:
                    await book.close()
            elif book.started:
                await book.restart()

    async def close(self) -> None:
        books, self._books = list(self._books.values()), {}
        for book in books:
            if book.started:
                await book.close()


class Notebooks(NotebookShelf):
    """All local child-process notebooks of a panel, by owner."""

    def __init__(
        self,
        dsn: str,
        database: str | None,
        modules: list[str],
        *,
        timeout: float = 600.0,
        idle: float = 1800.0,
        limits: NotebookLimits = LIMITS,
        store: NotebookStore | None = None,
        policy: OutputPolicy | None = None,
        retention_days: int | None = None,
        clock: Callable[[], float] = time.time,
        login_check: Callable[[str], Awaitable[str | None]] | None = None,
        keys_provider: Callable[[], str | None] | None = None,
    ) -> None:
        super().__init__(
            self._make_process,
            timeout=timeout,
            idle=idle,
            limits=limits,
            store=store,
            policy=policy,
            retention_days=retention_days,
            clock=clock,
        )
        self._dsn = dsn
        self._database = database
        self._modules = modules
        self._login_check = login_check
        self._keys_provider = keys_provider

    def _make_process(self, owner: str | None) -> ProcessLike:
        encryption_key = (
            self._keys_provider() if self._keys_provider is not None else None
        )
        return NotebookProcess(
            self._dsn,
            self._database,
            self._modules,
            limits=self._limits,
            login_check=self._login_check,
            encryption_key=encryption_key,
        )
