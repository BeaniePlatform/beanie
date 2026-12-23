from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

if TYPE_CHECKING:
    from beanie._odm.fields.encrypted import Keys


@dataclass(frozen=True)
class MigrationContext:
    """The database of one migration run: the client and the database the
    migrations and their log work on. It is given to `MigrationNode.build`,
    so two runs on two databases in one process do not share anything.
    The run that opened the context closes it."""

    client: AsyncMongoClient
    database: AsyncDatabase
    keys: Keys | None = None

    @classmethod
    def open(
        cls,
        uri: str,
        database_name: str,
        *,
        keys: Keys | None = None,
    ) -> MigrationContext:
        client: AsyncMongoClient = AsyncMongoClient(uri)
        return cls(
            client=client,
            database=client.get_database(database_name),
            keys=keys,
        )

    async def close(self) -> None:
        await self.client.close()
