from pymongo.asynchronous.database import AsyncDatabase

from beanie._odm import binding
from beanie.exceptions import MongoDBVersionError

MINIMUM_SERVER = 6
"""The oldest MongoDB major version Beanie 3 works with."""


def check_server_version(version: str, minimum: int) -> int:
    """The major version of `version`; MongoDBVersionError when it is older
    than `minimum`."""
    major = int(version.split(".")[0])
    if major < minimum:
        raise MongoDBVersionError(
            f"Beanie 3 needs MongoDB {minimum}.0 or newer, the "
            f"server is {version}",
            hint=f"Use MongoDB {minimum} or newer.",
        )
    return major


class ServerInfo:
    """The database's major version and its existing collection names,
    looked up once per `init_beanie()` call and shared by every model
    being initialized - without this, each model would trigger its own
    `buildInfo`/`list_collection_names` round-trip even though the
    answer is the same database-wide for all of them.

    `database_major_version` stays at its `-1` "not loaded" sentinel
    until `load()` runs - `fast_start` skips `load()` entirely, in
    which case a `Document`'s own class-level default (6, the oldest
    supported server) is used instead, and the version is not checked; see
    `DocumentInitializer.init_document()`.
    """

    def __init__(self) -> None:
        self.database_major_version: int = -1
        self.version: str = ""
        self.existing_collections: list[str] = []

    async def load(self, database: AsyncDatabase) -> None:
        server_info = await database.command({"buildInfo": 1})
        self.version = str(server_info["version"])
        self.database_major_version = check_server_version(
            self.version, MINIMUM_SERVER
        )
        binding.record_client_version(
            database.client, self.database_major_version
        )
        self.existing_collections = await database.list_collection_names(
            authorizedCollections=True, nameOnly=True
        )
