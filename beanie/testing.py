"""
Helpers for the tests of an application that uses Beanie.

    from beanie.testing import reset

    reset()   # in the teardown of a test

    async with init_test_db([Item]) as db:   # a database that is dropped
        ...
"""

import asyncio
from collections.abc import Generator, Sequence
from types import TracebackType
from typing import Any
from uuid import uuid4

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie._moved import publish
from beanie._odm import process_state
from beanie._odm.utils.init.orchestrator import ModelRef, init_beanie

__all__ = ["ThrowawayDatabase", "init_test_db", "reset"]


def reset() -> None:
    """Forget everything `init_beanie()` and `add_database()` keep for the
    process: the databases each class is prepared for, the block of
    `Database` block that is open, the collections of other databases, the
    owners and the set-up classes of each collection, the names of the models,
    the cache backends, the server versions that were read, the sets of
    settings of the classes and the paths of the `Sensitive` fields. Every
    class is "not initialized" again. The open block is forgotten in the
    current context only. Call it in the
    teardown of a test, then call `init_beanie()` again. It does not close a
    client and does not touch a database."""
    process_state.clear_all()


class ThrowawayDatabase:
    """A database that exists for one test: `client`, `database` and `name`.
    `init_test_db()` makes it; `await` it (or use `async with`) to call
    `init_beanie()`. `close()` calls `reset()`, drops the database and closes
    the client. It does each step even when an earlier one raised, raises the
    first error at the end, and does nothing the second time."""

    def __init__(
        self,
        document_models: Sequence[ModelRef],
        dsn: str,
        name: str,
        init_options: dict[str, Any],
    ) -> None:
        self.client: AsyncMongoClient[Any] = AsyncMongoClient(dsn)
        self.name = name
        self.database: AsyncDatabase[Any] = self.client[name]
        self._models = document_models
        self._options = init_options
        self._opened = False
        self._closed = False

    async def _open(self) -> "ThrowawayDatabase":
        if self._opened:
            return self
        self._opened = True
        try:
            await init_beanie(
                database=self.database,
                document_models=self._models,
                **self._options,
            )
        except BaseException:
            await self.close()
            raise
        return self

    def __await__(self) -> Generator[Any, None, "ThrowawayDatabase"]:
        return self._open().__await__()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors: list[BaseException] = []
        try:
            reset()
        except Exception as error:
            errors.append(error)
        try:
            await self.client.drop_database(self.name)
        except Exception as error:
            errors.append(error)
        try:
            await self.client.close()
            await asyncio.sleep(0)
        except Exception as error:
            errors.append(error)
        if errors:
            raise errors[0]

    async def __aenter__(self) -> "ThrowawayDatabase":
        return await self._open()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()


def init_test_db(
    document_models: Sequence[ModelRef],
    *,
    dsn: str = "mongodb://localhost:27017",
    name: str | None = None,
    **init_options: Any,
) -> ThrowawayDatabase:
    """A client for `dsn` and a database named `beanie_test_<random>` (or
    `name`) for one test. `await init_test_db([Item])` or
    `async with init_test_db([Item]) as db:` calls `init_beanie()` for
    `document_models` and gives the `ThrowawayDatabase`. `init_options` go to
    `init_beanie()` unchanged. Nothing is read from the environment. If
    `init_beanie()` fails, the database and the client are cleaned up and the
    error is raised."""
    return ThrowawayDatabase(
        document_models,
        dsn,
        name or f"beanie_test_{uuid4().hex[:12]}",
        dict(init_options),
    )


publish(__name__, __all__)
