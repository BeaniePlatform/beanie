"""
`setup()` and the session it returns.

Inside the admin panel the process of the notebook has made the client, the
database, the chart and the models already, and tells it here with `install`;
`setup()` then returns those and refuses a change of the connection. Outside
the panel `setup()` reads the environment, makes them once and returns the
same session on every later call, even when the first calls come together.
The session changes only with `install` and `forget`, never by a call of
`setup()`.

`setup(*, uri)` returns an object with the fields `client`, `db`, `chart`
and `models`, kept as one session of the process.
"""

from __future__ import annotations

import asyncio
import os
import threading
from dataclasses import dataclass
from typing import Any

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from beanie._env_names import EnvName
from beanie._text import comma_list
from beanie.exceptions import NotebookError

URI_ENV = EnvName.NOTEBOOK_URI
MODELS_ENV = EnvName.NOTEBOOK_MODELS


class _OutsideChart:
    """The chart of a notebook that runs outside the panel: nothing to draw
    into, so it says where charts are drawn instead of failing quietly."""

    def _refuse(self, *args: Any, **kwargs: Any) -> None:
        raise NotebookError(
            "chart draws in the Beanie admin notebook; outside it use your "
            "own plotting library (for example matplotlib)",
            "chart",
            hint="Call chart() in the Beanie admin notebook, or draw with your own plotting library.",
        )

    bar = line = hist = _refuse


@dataclass(frozen=True)
class NotebookSession:
    """What a notebook cell works with."""

    client: AsyncMongoClient[Any]
    db: AsyncDatabase[Any]
    chart: Any
    models: tuple[type[Any], ...]


class _State:
    """What the process keeps between calls: the session, and the lock that
    lets one first call at a time make it. A thread has its own event loop,
    and a lock of an event loop does not stop another thread, so this is a
    lock of the process."""

    session: NotebookSession | None = None
    lock = threading.Lock()


_STATE = _State()  # the one place of the state of this package


def install(session: NotebookSession) -> None:
    """The panel process tells `setup()` what it made."""
    _STATE.session = session


def forget() -> None:
    """The session is over (the client is closed by whoever made it)."""
    _STATE.session = None


async def _hold_the_lock() -> None:
    """Wait for the lock of the process without stopping the event loop; a
    call that is cancelled while it waits never takes the lock."""
    while not _STATE.lock.acquire(blocking=False):
        await asyncio.sleep(0.005)


async def setup(*, uri: str | None = None) -> NotebookSession:
    """
    Give the notebook its client, database, chart and models.

    It can be called again: it returns the same session, also from another
    thread. Where the panel runs the notebook the connection is the panel's,
    and once a session is made it cannot be changed, so `uri` is refused.
    Outside the panel the address is `uri` or the environment variable
    `BEANIE_NOTEBOOK_URI`, and the modules with your models are in
    `BEANIE_NOTEBOOK_MODELS` (separated by commas).
    """
    await _hold_the_lock()
    try:
        if _STATE.session is not None:
            if uri is not None:
                raise NotebookError(
                    "the connection of this notebook is already set (by the "
                    "panel, or by an earlier call of setup), so "
                    "setup(uri=...) cannot change it; call setup() without "
                    "uri, or restart the kernel to use another address",
                    "setup",
                    hint="Call setup() without uri, or restart the kernel to use another address.",
                )
            return _STATE.session
        address = uri or os.environ.get(URI_ENV)
        if not address:
            raise NotebookError(
                "setup needs the address of the database: set the "
                f"environment variable {URI_ENV} (for example "
                "mongodb://localhost:27017/mydb) or call setup(uri=...)",
                "setup",
                hint='Set the environment variable or call setup(uri="mongodb://localhost:27017/mydb").',
            )
        _STATE.session = await _build(address)
        return _STATE.session
    finally:
        _STATE.lock.release()


async def _build(address: str) -> NotebookSession:
    from beanie import init_beanie
    from beanie._odm.utils.error_text import database_error_text
    from beanie.platform.access._connect import pick_database
    from beanie.platform.introspection._models import load_models

    modules = comma_list(os.environ.get(MODELS_ENV, ""))
    client: AsyncMongoClient[Any] = AsyncMongoClient(address)
    try:
        database = pick_database(client, None)
        models = load_models(modules) if modules else []
        if models:
            await init_beanie(
                database=database,
                document_models=list(models),
                skip_indexes=True,
                skip_search_indexes=True,
            )
    except BaseException as error:
        await client.close()
        if isinstance(error, PyMongoError):
            raise NotebookError(
                # the driver text can hold server addresses and filters: the
                # message has the kind and the code, the error is the cause
                f"setup could not use the database: "
                f"{database_error_text(error)}",
                "setup",
                hint="Check the address, that the server runs, and the user and password.",
            ) from error
        raise
    return NotebookSession(client, database, _OutsideChart(), tuple(models))
