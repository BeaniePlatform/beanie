"""The lifespan that starts Beanie."""

from __future__ import annotations

import inspect
from collections.abc import Iterable, Sequence
from types import TracebackType
from typing import Any

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document, init_beanie
from beanie.exceptions import FastAPISetupError, StateError


class BeanieLifespan:
    """
    Starts Beanie when the app starts. Give it to FastAPI as `lifespan=`, or
    use it with `async with` inside your own lifespan. See `beanie_lifespan`.
    """

    def __init__(
        self,
        *,
        document_models: Sequence[type[Document] | str],
        connection_string: str | None,
        database: str | AsyncDatabase[Any],
        init_options: dict[str, Any],
    ) -> None:
        self._document_models = list(document_models)
        self._connection_string = connection_string
        self._database = database
        self._init_options = init_options
        self.client: AsyncMongoClient[Any] | None = None
        self._running = False

    def __call__(self, app: Any = None) -> BeanieLifespan:
        return self

    async def __aenter__(self) -> None:
        if self._running:
            raise StateError(
                "this lifespan is already running",
                hint="Leave the first `async with` (or the first app) before you enter it again, or make a second beanie_lifespan.",
            )
        self._running = True
        try:
            if isinstance(self._database, str):
                self.client = AsyncMongoClient(self._connection_string)
                database = self.client[self._database]
            else:
                database = self._database
            await init_beanie(
                database=database,
                document_models=self._document_models,
                **self._init_options,
            )
        except BaseException:
            await self._close()
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._close()

    async def _close(self) -> None:
        self._running = False
        # only a client made here is closed, one you passed is yours
        if self.client is not None:
            await self.client.close()


def beanie_lifespan(
    *,
    document_models: Sequence[type[Document] | str],
    database: str | AsyncDatabase[Any] | None = None,
    connection_string: str | None = None,
    **init_options: Any,
) -> BeanieLifespan:
    """
    The lifespan of a FastAPI app that starts Beanie.

    With a connection string and a database name the lifespan makes the client and closes
    it when the app stops:

        app = FastAPI(lifespan=beanie_lifespan(
            connection_string="mongodb://localhost:27017", database="shop",
            document_models=[Product],
        ))

    With a database you made yourself it only calls `init_beanie`, the client
    stays yours:

        app = FastAPI(lifespan=beanie_lifespan(
            database=db, document_models=[Product]
        ))

    Inside your own lifespan use `async with beanie_lifespan(...):`. Other
    keyword arguments go to `init_beanie`.
    """
    if isinstance(document_models, str | bytes) or not isinstance(
        document_models, Iterable
    ):
        raise FastAPISetupError(
            "document_models must be a list of classes or import paths, not "
            f"{document_models!r}",
            hint="Write document_models=[Product] or document_models=['app.models.Product'] (a list).",
        )
    try:
        inspect.signature(init_beanie).bind_partial(
            database=None, document_models=[], **init_options
        )
    except TypeError as error:
        raise FastAPISetupError(
            f"init_beanie does not take this option: {error}",
            hint="Check the spelling of the keyword arguments; they go to init_beanie.",
        ) from error
    if database is None:
        raise FastAPISetupError(
            "beanie_lifespan needs a database: a name with connection_string=..., or a "
            "database object",
            hint="Example: beanie_lifespan(connection_string='mongodb://localhost', database='shop', ...).",
        )
    if isinstance(database, str):
        if not database.strip():
            raise FastAPISetupError(
                f"database name must be a non-empty string, not {database!r}",
                hint="Pass a database name such as database='shop'.",
            )
        if connection_string is None:
            raise FastAPISetupError(
                "a database name needs a connection_string: "
                "beanie_lifespan(connection_string=..., "
                "database='shop', ...), or pass a database object",
                hint="Example: beanie_lifespan(connection_string='mongodb://localhost', database='shop', ...).",
            )
        if (
            not isinstance(connection_string, str)
            or not connection_string.strip()
        ):
            raise FastAPISetupError(
                f"connection_string must be a non-empty string, not {connection_string!r}",
                hint="Example: beanie_lifespan(connection_string='mongodb://localhost', database='shop', ...).",
            )
    elif isinstance(database, AsyncDatabase):
        if connection_string is not None:
            raise FastAPISetupError(
                "pass either a connection_string with a database name, or a database object, "
                "not a connection_string with a database object",
                hint="Pass one of the two: a connection_string with a database name, or a database object.",
            )
    else:
        raise FastAPISetupError(
            "database must be a database name (str) or a PyMongo AsyncDatabase, "
            f"not {database!r}",
            hint="Pass database='shop' with connection_string=..., or pass a PyMongo AsyncDatabase object.",
        )
    return BeanieLifespan(
        document_models=document_models,
        connection_string=connection_string,
        database=database,
        init_options=init_options,
    )
