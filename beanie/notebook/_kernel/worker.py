"""
The worker: the process that runs the cells of one notebook.

The supervisor starts it with its standard input on /dev/null, its standard
output and error on pipes the supervisor reads as plain captured text, and ONE
extra descriptor, an end of a socketpair, whose number is the only argument.
The worker has no way to write to the real pipe of the container, so code in a
cell cannot forge a message of the protocol (design note, section 3b).

Messages from the supervisor: `cell.run` (a request, answered at once),
`cell.cancel` and `session.exit`. Messages to the supervisor: `ready`,
`cell.output`, `cell.done` and the answer to `cell.run`.

A cell runs with top-level await in one shared namespace; the value of its
last expression is shown. Nothing here is a sandbox: the container is.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import signal
import socket
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from beanie._env_names import EnvName
from beanie.exceptions import OwnImageError
from beanie.notebook._kernel import protocol, values
from beanie.notebook._kernel.cell import (
    run_cell,
)
from beanie.notebook._kernel.chart import Chart
from beanie.notebook._kernel.output_buffer import FORWARD_SECONDS
from beanie.notebook._kernel.values import (
    Output,
    cut,
)
from beanie.notebook._limits import LIMITS, NotebookLimits

# -- the link to the supervisor ----------------------------------------------------


class Link:
    """The socket to the supervisor: lines in on a thread, lines out under a lock."""

    def __init__(
        self,
        sock: socket.socket,
        loop: asyncio.AbstractEventLoop,
        limit: int = protocol.MAX_MESSAGE,
    ) -> None:
        self.limit = limit
        self._sock = sock
        self._file = sock.makefile("rb")
        self._lock = threading.Lock()
        self._loop = loop
        self.inbox: asyncio.Queue[protocol.Message | None] = asyncio.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _deliver(self, message: protocol.Message | None) -> bool:
        """Put a message in the inbox of the loop. False when the loop is
        gone (the worker has ended): the reader then ends too."""
        try:
            self._loop.call_soon_threadsafe(self.inbox.put_nowait, message)
        except RuntimeError:
            return False
        return True

    def _read(self) -> None:
        try:
            for line in self._file:
                try:
                    message = protocol.decode(line, self.limit)
                    protocol.check_to_kernel(message)
                except protocol.ProtocolError:
                    break
                if not self._deliver(message):
                    return
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                self._file.close()
        self._deliver(None)

    def send(self, message: dict[str, Any]) -> None:
        data = protocol.encode(message, self.limit)
        with self._lock:
            self._sock.sendall(data)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)
        if self.reader.is_alive() and self.reader is not threading.current_thread():
            self.reader.join(timeout=1.0)


# -- the loop --------------------------------------------------------------------


@dataclass(frozen=True)
class _Connection:
    """Database handle and optional rights guard held by the worker loop."""

    database: Any = None
    guard: Any = None


def connect(
    namespace: dict[str, Any], uri: str, rights: str | None = None
) -> tuple[_Connection, str | None]:
    """Make the database client of the cell from the connection string of the
    session: `client` is placed in `namespace`, while the database handle and
    optional rights guard stay internal to the worker (notebook cells read
    through registered Beanie `Document` models, never a `db` global). The
    client does not connect until the first use. A profile that cannot be
    applied leaves no database handle or guard at all.
    Returns `(connection, warning_or_none)`."""
    try:
        from pymongo import AsyncMongoClient
        from pymongo.errors import ConfigurationError
    except ImportError:
        return _Connection(), "this notebook image has no database driver"
    client: Any = AsyncMongoClient(uri)
    namespace["client"] = client
    try:
        database = client.get_default_database()
    except ConfigurationError:
        database = None
    if rights is None:
        return _Connection(database=database), None
    try:
        from beanie.notebook._guard import Guard, RightsProfile
    except ImportError:
        return (
            _Connection(),
            "this notebook image has no Beanie, so it cannot fence what the "
            "cells read for your role: use an image that has it",
        )
    try:
        profile = RightsProfile.model_validate_json(rights)
    except ValueError:
        return (
            _Connection(),
            "the rights of your role could not be read, so the notebook has "
            "no database: tell the administrator",
        )
    return _Connection(database=database, guard=Guard(profile)), None


def tell_setup(
    namespace: dict[str, Any], chart: Any, database: Any = None
) -> None:
    """Tell `beanie.notebook.setup()` what this kernel made (the client, the
    database, the chart and the classes of the cell), so a cell that calls
    `setup()` gets them and never needs the address in the environment. An
    image without Beanie has no `setup()`, so nothing is done there."""
    try:
        from beanie import Document
        from beanie.notebook._session import NotebookSession, forget, install
    except ImportError:
        return
    client = namespace.get("client")
    if client is None or database is None:
        forget()  # a login without a database ends what an earlier one made
        return
    models = tuple(
        value
        for value in namespace.values()
        if isinstance(value, type) and issubclass(value, Document)
    )
    install(
        NotebookSession(client=client, db=database, chart=chart, models=models)
    )


TOO_BIG = protocol.TOO_BIG


def send_fitting(link: Link, done: dict[str, Any]) -> None:
    """Send `cell.done` as one message (`protocol.fit_done`); the trace of the
    error is cut too when the output is."""
    body = protocol.fit_done(
        done,
        link.limit,
        lambda error: {
            **error,
            "trace": cut(error["trace"], LIMITS.max_error_message),
        },
    )
    link.send(protocol.notification(protocol.Method.CELL_DONE, body))


MODULES_ENV = EnvName.NOTEBOOK_MODELS
IMPORT_SECONDS = (
    60.0  # the most the import of the models of an own image may take
)


async def prepare_models(
    namespace: dict[str, Any],
    text: str,
    *,
    database: Any = None,
    guard: Any = None,
) -> str | None:
    """Set up the classes of the application over the connection of the
    session (nothing is created in the database). With `BEANIE_NOTEBOOK_MODELS`
    (an own image) the REAL classes are imported and compared with the
    description of the admin service. Without it (the default image) the
    notebook has no application models and nothing is done.
    Returns the words to tell the person when it cannot, else None; the
    classes are then names in every cell."""
    modules = os.environ.get(MODULES_ENV)
    if not modules:
        return None
    try:
        from pymongo.errors import OperationFailure

        import beanie
        from beanie import Document
    except ImportError:
        return (
            "this notebook image has no Beanie, so it cannot set up your "
            "models: use an image that has it"
        )
    if database is None:
        return (
            "the connection string of the notebook names no database, so "
            "your models cannot be set up: give it a database"
        )
    documents: list[type[Any]] = []
    try:
        # the import runs application code: on a thread, with a limit, so a
        # module that waits for the network does not hold the worker
        try:
            classes = await asyncio.wait_for(
                asyncio.to_thread(real_classes, modules, text),
                IMPORT_SECONDS,
            )
        except TimeoutError:
            raise OwnImageError(
                f"the models of the image did not finish importing in "
                f"{IMPORT_SECONDS:g} seconds: they must import with no "
                "network",
                hint="Remove network calls from model module imports and rebuild the image.",
            ) from None
        from beanie.documents import View

        documents = [
            cls
            for cls in classes.values()
            if isinstance(cls, type) and issubclass(cls, (Document, View))
        ]
        if guard is not None:
            # Initialize and fence ALL models (including Link/BackLink targets)
            # so allowed models with Link[ForbiddenModel] start cleanly, while
            # omitting forbidden classes from cell globals.
            from beanie._sensitive import _collection_of

            allowed = set(
                guard.allowed(_collection_of(cls) for cls in documents)
            )
            dropped = {
                cls for cls in documents if _collection_of(cls) not in allowed
            }
            classes = {
                name: cls
                for name, cls in classes.items()
                if cls not in dropped
            }
        await beanie.init_beanie(
            database=database,
            document_models=documents,
            skip_indexes=True,
            skip_search_indexes=True,
        )
        if guard is not None:
            from beanie.notebook._guarded import fence_models

            fence_models(documents, guard)
    except OwnImageError as error:
        return str(error)
    except OperationFailure as error:
        code = getattr(error, "code", None)
        if code == 13 and (
            "create" in str(error)
            or await _has_missing_view_or_timeseries(database, documents)
        ):
            # init_beanie makes a time series or a view that is not there yet,
            # and the login of the notebook can only read
            return (
                "a time series or a view of your models does not exist yet in "
                "this database: create it with your application, then start "
                "the notebook (the login of the notebook can only read)"
            )
        return (
            "the database refused a command of the setup "
            f"(code {code if code is not None else 'unknown'}): check the "
            "rights of the login of the notebook"
        )
    except Exception as error:
        return (
            f"your models could not be set up ({type(error).__name__}): "
            f"{cut(str(error), LIMITS.max_failed_message)}"
        )
    namespace.update(classes)
    return None


async def _has_missing_view_or_timeseries(
    database: Any, models: list[type[Any]]
) -> bool:
    """True when any View or TimeSeries model's collection is absent in `database`."""
    from pymongo.errors import OperationFailure

    from beanie._sensitive import _collection_of
    from beanie.documents import View

    needed: list[str] = []
    for cls in models:
        settings = getattr(cls, "Settings", None)
        if issubclass(cls, View) or getattr(settings, "timeseries", None) is not None:
            needed.append(_collection_of(cls))
    if not needed:
        return False
    try:
        existing = set(await database.list_collection_names())
    except OperationFailure:
        return False
    return any(name not in existing for name in needed)


def real_classes(modules: str, expected_text: str) -> dict[str, Any]:
    """Import the modules named in `BEANIE_NOTEBOOK_MODELS`, take the documents
    found there, describe them, and compare with the description of the admin
    service. The real classes come back only when nothing differs."""
    import json

    from beanie.platform.introspection._description import describe_models
    from beanie.platform.introspection._drift import compare_descriptions
    from beanie.platform.introspection._import import (
        ModelImportError,
        import_documents,
        module_names,
    )

    try:
        names = module_names(modules, MODULES_ENV)
        found = import_documents(names, MODULES_ENV)
    except ModelImportError as error:
        raise OwnImageError(
            str(error),
            hint="Check that BEANIE_NOTEBOOK_MODELS names importable modules in the image.",
        ) from None
    mine = describe_models(list(found.values())).data
    try:
        theirs = json.loads(expected_text)
    except ValueError:
        raise OwnImageError(
            "the description of the admin service is not JSON",
            hint="Restart the notebook session with a matching Beanie panel.",
        ) from None
    differences = compare_descriptions(theirs, mine)
    if differences:
        raise OwnImageError(
            "the models of this image are not the models of the admin "
            "service:\n  "
            + "\n  ".join(differences)
            + "\nRebuild the image from the current application code.",
            hint="Rebuild the notebook image from the current application code.",
        )
    return found


_SESSION_METHODS = frozenset(
    {
        protocol.Method.SESSION_LIMITS,
        protocol.Method.SESSION_MODELS,
        protocol.Method.SESSION_RIGHTS,
        protocol.Method.SESSION_LOGIN,
    }
)


class _LiveEmitter:
    """Forwards live `print` output as `cell.output` notifications, throttled
    to `FORWARD_SECONDS` and flushed by a timer even during tight sync loops."""

    def __init__(self, link: Link, cell_id: str) -> None:
        self._link = link
        self._cell_id = cell_id
        self._lock = threading.Lock()
        self._pending_name: str | None = None
        self._pending_text = ""
        self._sent = 0.0
        self._timer: threading.Timer | None = None
        self._closed = False

    def _send_chunks(self, name: str, text: str) -> None:
        def build(chunk: str) -> dict[str, Any]:
            return protocol.notification(
                protocol.Method.CELL_OUTPUT,
                {
                    "id": self._cell_id,
                    "item": {"type": "stream", "name": name, "text": chunk},
                },
            )

        for chunk in protocol.split_text_for_message(
            build, text, self._link.limit
        ):
            with contextlib.suppress(OSError):
                self._link.send(build(chunk))

    def emit(self, name: str, text: str) -> None:
        if not text:
            return
        to_send: list[tuple[str, str]] = []
        with self._lock:
            if self._closed:
                return
            if self._pending_name is not None and self._pending_name != name:
                to_send.append((self._pending_name, self._pending_text))
                self._pending_name = None
                self._pending_text = ""
            self._pending_name = name
            self._pending_text += text
            now = time.monotonic()
            if now - self._sent >= FORWARD_SECONDS:
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                to_send.append((self._pending_name, self._pending_text))
                self._pending_name = None
                self._pending_text = ""
                self._sent = now
            elif self._timer is None:
                delay = max(0.001, self._sent + FORWARD_SECONDS - now)
                timer = threading.Timer(delay, self.flush)
                timer.daemon = True
                self._timer = timer
                timer.start()
        for flush_name, flush_text in to_send:
            self._send_chunks(flush_name, flush_text)

    def flush(self) -> None:
        with self._lock:
            self._timer = None
            if self._closed or self._pending_name is None:
                return
            name, text = self._pending_name, self._pending_text
            self._pending_name = None
            self._pending_text = ""
            self._sent = time.monotonic()
        self._send_chunks(name, text)

    def close(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._closed = True
            name, text = self._pending_name, self._pending_text
            self._pending_name = None
            self._pending_text = ""
        if name is not None and text:
            self._send_chunks(name, text)


async def serve(
    sock: socket.socket, max_message: int = protocol.MAX_MESSAGE
) -> None:
    loop = asyncio.get_running_loop()
    link = Link(sock, loop, max_message)
    chart = Chart()
    namespace: dict[str, Any] = {
        "__name__": "__notebook__",
        "chart": chart,
    }
    try:
        await _serve_loop(link, chart, namespace)
    finally:
        link.close()
        client = namespace.get("client")
        if client is not None and hasattr(client, "close"):
            with contextlib.suppress(Exception):
                await client.close()


async def _serve_loop(
    link: Link, chart: Chart, namespace: dict[str, Any]
) -> None:
    models_text: str | None = None  # the description, until the login
    limits = LIMITS
    rights_text: str | None = None  # the rights profile, until the login
    connection = _Connection()
    logged_in = False
    deferred: deque[protocol.Message] = deque()
    link.send(protocol.ready())
    while True:
        message = deferred.popleft() if deferred else await link.inbox.get()
        if message is None or message.method == protocol.Method.SESSION_EXIT:
            return
        if message.method == protocol.Method.SESSION_LIMITS:
            numbers = message.params.get("limits")
            if isinstance(numbers, dict) and protocol.limits_fit(numbers):
                limits = NotebookLimits(**numbers)
            continue
        if message.method == protocol.Method.SESSION_MODELS:
            models = message.params.get("models")
            if isinstance(models, str):
                models_text = models
            continue
        if message.method == protocol.Method.SESSION_RIGHTS:
            rights = message.params.get("rights")
            if isinstance(rights, str):
                rights_text = rights
                if logged_in:
                    link.send(
                        protocol.notification(
                            protocol.Method.LOG,
                            {
                                "level": "warning",
                                "text": "the rights of the role came after "
                                "the login and were not applied; they take "
                                "effect at the next start of the notebook",
                            },
                        )
                    )
            continue
        if message.method == protocol.Method.SESSION_LOGIN:
            uri = message.params.get("uri")
            if isinstance(uri, str):
                logged_in = True
                values.use_scrubber(uri)
                connection, told = connect(namespace, uri, rights_text)
                if told is not None:
                    link.send(
                        protocol.notification(
                            protocol.Method.LOG,
                            {"level": "warning", "text": told},
                        )
                    )
                elif models_text is not None:
                    problem = await prepare_models(
                        namespace,
                        models_text,
                        database=connection.database,
                        guard=connection.guard,
                    )
                    if problem is not None:
                        link.send(
                            protocol.notification(
                                protocol.Method.SESSION_ERROR,
                                {"text": problem},
                            )
                        )
                if told is None:
                    tell_setup(namespace, chart, database=connection.database)
            continue
        if message.method != protocol.Method.CELL_RUN:
            continue  # a cancel with no cell running
        ident = message.id
        if ident is None:
            link.send(
                protocol.notification(
                    protocol.Method.LOG,
                    {
                        "level": "warning",
                        "text": "a cell.run without an id was ignored",
                    },
                )
            )
            continue
        cell_id = str(message.params.get("id", ""))
        link.send(protocol.response(ident, {"started": True}))
        sink: list[Output] = []
        chart.sink = sink
        emitter = _LiveEmitter(link, cell_id)
        guard = connection.guard
        if guard is not None:
            guard.take_reads()  # a new cell starts with an empty list
        task = asyncio.create_task(
            run_cell(
                str(message.params.get("code", "")),
                namespace,
                sink,
                limits,
                on_write=emitter.emit,
            )
        )
        status = protocol.CellStatus.OK
        while not task.done():
            waiting = asyncio.create_task(link.inbox.get())
            await asyncio.wait(
                {task, waiting}, return_when=asyncio.FIRST_COMPLETED
            )
            if not waiting.done():
                waiting.cancel()
                continue
            extra = waiting.result()
            if extra is None or extra.method == protocol.Method.SESSION_EXIT:
                emitter.close()
                task.cancel()
                return
            if extra.method == protocol.Method.CELL_CANCEL:
                # a cell that is over already is not stopped (cancel() says so)
                if task.cancel():
                    status = protocol.CellStatus.STOPPED
                continue
            if extra.method in _SESSION_METHODS:
                deferred.append(extra)
                continue
            link.send(
                protocol.notification(
                    protocol.Method.LOG,
                    {
                        "level": "warning",
                        "text": f"{extra.method} came while a cell ran and "
                        "was ignored",
                    },
                )
            )
        try:
            failed = await task
        except asyncio.CancelledError:
            failed = None
            status = protocol.CellStatus.STOPPED
        finally:
            emitter.close()
        if failed is not None and status == protocol.CellStatus.OK:
            status = protocol.CellStatus.ERROR
        done: dict[str, Any] = {
            "id": cell_id,
            "status": status,
            "outputs": sink,
            "error": failed,
        }
        if guard is not None:
            done["reads"] = list(protocol.read_names(list(guard.take_reads())))
        send_fitting(link, done)


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="beanie.notebook._kernel.worker")
    parser.add_argument("fd", type=int)
    parser.add_argument(
        "--max-message", type=int, default=protocol.MAX_MESSAGE
    )
    got = parser.parse_args(args)
    # the supervisor blocks SIGTERM and SIGINT for itself: a worker (and what
    # a cell starts) gets them as usual
    posix_signal: Any = signal  # Linux only: see the supervisor
    posix_signal.pthread_sigmask(posix_signal.SIG_SETMASK, set())
    with socket.socket(fileno=got.fd) as sock:
        asyncio.run(serve(sock, got.max_message))


if __name__ == "__main__":
    main()
