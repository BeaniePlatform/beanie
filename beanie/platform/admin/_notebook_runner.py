"""
The notebook process: runs the cells of one notebook.

The panel starts this as `python -m beanie.platform.admin._notebook_runner`
and talks to it in JSON lines over stdin and stdout. The connection comes in
environment variables, which are popped from `os.environ` at startup to reduce
accidental leaks. On Linux the initial process environment remains readable in
`/proc/self/environ` and the database client is already in-process: local mode
is not a sandbox.

Messages from the panel: {"op": "run", "id", "code"}, {"op": "cancel"} and
{"op": "exit"}. Messages to the panel: {"type": "ready", "models"},
{"type": "failed", "error"} and {"type": "done", "id", "status", "outputs",
"error"}.

A cell runs with top-level await in one shared namespace, and the value of its
last expression is shown. Nothing here is a sandbox: a cell can do whatever
this process and its database user can do.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from typing import TYPE_CHECKING, Any, TextIO

from beanie._encryption._keys import decode_root_key
from beanie._env_names import EnvName
from beanie._odm.utils.error_text import with_hint
from beanie._text import comma_list
from beanie.exceptions._admin import NotebookError
from beanie.notebook._kernel.cell import run_cell
from beanie.notebook._kernel.chart import Chart
from beanie.notebook._kernel.values import cut, outputs_for, use_scrubber
from beanie.notebook._limits import (
    ENV_NAME,
    NotebookLimits,
    limits_from_env,
)
from beanie.notebook._session import NotebookSession, forget, install

if TYPE_CHECKING:
    from pymongo import AsyncMongoClient

log = logging.getLogger("beanie.notebook.runner")
_RESERVED_NAMES = frozenset({"__name__", "agg", "chart", "client"})


class Channel:
    """The two ends of the protocol, kept away from what cells print."""

    def __init__(self) -> None:
        self.reader: TextIO = os.fdopen(
            os.dup(0), "r", encoding="utf-8", newline="\n"
        )
        self.writer: TextIO = os.fdopen(
            os.dup(1), "w", encoding="utf-8", newline="\n"
        )
        quiet = os.open(os.devnull, os.O_RDWR)
        os.dup2(quiet, 0)
        os.dup2(quiet, 1)
        os.close(quiet)

    def send(self, message: dict[str, Any]) -> None:
        self.writer.write(json.dumps(message, ensure_ascii=True) + "\n")
        self.writer.flush()


def listen(
    channel: Channel,
    loop: asyncio.AbstractEventLoop,
    inbox: asyncio.Queue[dict[str, Any] | None],
) -> None:
    """Read the panel's messages in a thread, so a cell cannot block them."""

    def post(message: dict[str, Any] | None) -> bool:
        # the session may end and close its loop while this thread still
        # reads: nobody is left to listen, so the thread stops
        try:
            loop.call_soon_threadsafe(inbox.put_nowait, message)
        except RuntimeError:
            if loop.is_closed():
                return False
            raise
        return True

    def read() -> None:
        for line in channel.reader:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and not post(message):
                return
        post(None)

    threading.Thread(target=read, daemon=True).start()


async def prepare(
    chart: Chart,
) -> tuple[dict[str, Any], list[str], AsyncMongoClient[Any]]:
    """
    Connect, load the models and make the namespace of the notebook.

    The caller owns the connection that comes back and closes it. When the
    start fails the connection is closed here, so nobody is left holding it.
    """
    from pymongo import AsyncMongoClient

    from beanie import agg as aggregation
    from beanie import init_beanie
    from beanie.platform.access._connect import pick_database
    from beanie.platform.introspection._models import load_models

    dsn = os.environ.pop("BEANIE_NOTEBOOK_DSN", "")
    raw_key = os.environ.pop(EnvName.KEYS, "").strip()
    use_scrubber(dsn, extra=(raw_key,) if raw_key else ())
    keys = decode_root_key(raw_key) if raw_key else None
    name = os.environ.pop("BEANIE_NOTEBOOK_DATABASE", "") or None
    modules = comma_list(os.environ.pop("BEANIE_NOTEBOOK_MODELS", ""))
    client: AsyncMongoClient[Any] = AsyncMongoClient(dsn)
    try:
        database = pick_database(client, name)
        models = load_models(modules) if modules else []
        seen: dict[str, str] = {}
        for model in models:
            model_name = model.__name__
            if model_name in _RESERVED_NAMES:
                raise NotebookError(
                    f"model {model_name!r} ({model.__module__}) collides with "
                    f"reserved notebook name {model_name!r}",
                    hint=f"Rename the model class {model_name!r} so it does not "
                    "collide with agg, chart, or client.",
                )
            previous = seen.get(model_name)
            if previous is not None:
                raise NotebookError(
                    f"duplicate notebook model name {model_name!r} in "
                    f"{previous} and {model.__module__}",
                    hint=f"Rename one of the {model_name!r} model classes so "
                    "each model has a unique name.",
                )
            seen[model_name] = model.__module__
        if models:
            await init_beanie(
                database=database,
                document_models=list(models),
                keys=keys,
                skip_indexes=True,
                skip_search_indexes=True,
            )
    except BaseException:
        await client.close()
        raise
    namespace: dict[str, Any] = {m.__name__: m for m in models}
    namespace.update(
        {
            "__name__": "__notebook__",
            "agg": aggregation,
            "chart": chart,
            "client": client,
        }
    )
    install(
        NotebookSession(
            client=client,
            db=database,
            chart=chart,
            models=tuple(models),
        )
    )
    return namespace, [m.__name__ for m in models], client


async def serve(channel: Channel) -> None:
    loop = asyncio.get_running_loop()
    inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    listen(channel, loop, inbox)
    limits = limits_from_env(os.environ.pop(ENV_NAME, ""))
    chart = Chart()
    try:
        namespace, names, client = await prepare(chart)
    except Exception as error:
        log.exception("the notebook process could not be prepared")
        detail = (
            with_hint(error)
            if isinstance(error, NotebookError)
            else f"{type(error).__name__}: {error}"
        )
        if not isinstance(error, NotebookError) and (
            isinstance(error, KeyError)
            or isinstance(error.__cause__, KeyError)
        ):
            detail += (
                " (notebook processes receive only a minimal environment; "
                "avoid reading app environment variables at model import time)"
            )
        channel.send(
            {
                "type": "failed",
                "error": cut(detail, limits.max_failed_message),
            }
        )
        return
    try:
        await _serve_cells(channel, inbox, namespace, names, chart, limits)
    finally:
        use_scrubber(None)
        forget()
        await client.close()


async def _serve_cells(
    channel: Channel,
    inbox: asyncio.Queue[dict[str, Any] | None],
    namespace: dict[str, Any],
    names: list[str],
    chart: Chart,
    limits: NotebookLimits,
) -> None:
    channel.send({"type": "ready", "models": names})
    while True:
        message = await inbox.get()
        if message is None or message.get("op") == "exit":
            return
        if message.get("op") != "run":
            continue
        sink: list[dict[str, Any]] = []
        chart.sink = sink
        cell = asyncio.create_task(
            run_cell(
                str(message.get("code", "")),
                namespace,
                sink,
                limits,
                outputs_for,
            )
        )
        status = "ok"
        while not cell.done():
            waiting = asyncio.create_task(inbox.get())
            await asyncio.wait(
                {cell, waiting}, return_when=asyncio.FIRST_COMPLETED
            )
            if not waiting.done():
                waiting.cancel()
                continue
            extra = waiting.result()
            if extra is None or extra.get("op") == "exit":
                cell.cancel()
                return
            if extra.get("op") == "cancel":
                status = "stopped"
                cell.cancel()
            elif extra.get("op") == "run":
                channel.send(
                    {
                        "type": "done",
                        "id": extra.get("id"),
                        "status": "busy",
                        "outputs": [],
                        "error": {
                            "name": "NotebookBusyError",
                            "message": "another cell is already running in "
                            "this notebook (busy)",
                            "trace": "",
                        },
                    }
                )
        try:
            failed = await cell
        except asyncio.CancelledError:
            failed = None
            status = "stopped"
        outputs = sink
        if failed is not None and status == "ok":
            status = "error"
        try:
            channel.send(
                {
                    "type": "done",
                    "id": message.get("id"),
                    "status": status,
                    "outputs": outputs,
                    "error": failed,
                }
            )
        except (TypeError, ValueError) as send_error:
            channel.send(
                {
                    "type": "done",
                    "id": message.get("id"),
                    "status": "error",
                    "outputs": [],
                    "error": {
                        "name": type(send_error).__name__,
                        "message": cut(
                            f"the output could not be sent: {send_error}",
                            limits.max_error_message,
                        ),
                        "trace": "",
                    },
                }
            )


def main() -> None:
    channel = Channel()
    asyncio.run(serve(channel))


if __name__ == "__main__":
    main()
