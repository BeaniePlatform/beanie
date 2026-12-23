from collections.abc import Callable
from types import TracebackType
from typing import TYPE_CHECKING

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm.utils.init.server_info import ServerInfo

if TYPE_CHECKING:
    from beanie._odm.views import View
    from beanie.documents import Document


class InitResult:
    """
    What `init_beanie()` returns.

    - `database`: the main database, the one the models use by default.
    - `client`: the client of the main database.
    - `databases`: every database that was prepared, the main one first,
      then `databases=[...]`, then the ones made from `connection_strings`.
    - `document_models`: the initialised model classes.
    - `server_info`: the database version and collection names read at init.
    - `close()`: releases the classes of this result (they are "not set up"
      again, a class that a later `init_beanie()` set up is left alone), has
      the process forget what it kept for those classes (the registry in
      `process_state`) and closes the clients Beanie made itself (from
      `connection_string=` and `connection_strings=`). A client you gave to
      `init_beanie()` is yours and is never closed here.

    It is also an async context manager: leaving the block calls `close()`.
    """

    def __init__(
        self,
        database: AsyncDatabase,
        databases: list[AsyncDatabase],
        document_models: "list[type[Document] | type[View]]",
        server_info: ServerInfo,
        owned_clients: list[AsyncMongoClient],
    ) -> None:
        self.database = database
        self.databases = databases
        self.document_models = document_models
        self.server_info = server_info
        self._owned_clients = owned_clients
        # how to release the classes of the result; init_beanie sets it
        self._release_classes: Callable[[], None] | None = None

    @property
    def client(self) -> AsyncMongoClient:
        """The client of the main database."""
        return self.database.client

    async def close(self) -> None:
        """Release the classes of this result and close the clients Beanie
        made. Calling it again does nothing."""
        release, self._release_classes = self._release_classes, None
        if release is not None:
            release()
        owned, self._owned_clients = self._owned_clients, []
        for client in owned:
            await client.close()

    async def __aenter__(self) -> "InitResult":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()
