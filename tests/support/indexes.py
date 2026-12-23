"""What a test needs to see of the indexes of a collection.

`index_state` and `index_names` read the indexes the server holds.
`IndexCommandLog` is a real driver listener (no patching of the driver) that
sees the index commands a test sends to the server, `createIndexes` and
`dropIndexes`, in the order the server got them.

    log = IndexCommandLog()
    async with scratch_database("idx", listeners=[log]) as database:
        await init_on(database, Article)
        log.clear()
        await init_on(database, Article, allow_index_dropping=True)
        assert log.commands == []
"""

from typing import Any

from pymongo import monitoring
from pymongo.asynchronous.collection import AsyncCollection

ID_INDEX = "_id_"

CREATE = "createIndexes"
DROP = "dropIndexes"


async def index_state(
    collection: AsyncCollection[Any],
) -> dict[str, dict[str, Any]]:
    """The indexes of `collection` as `index_information()` reports them,
    without the key `v` (the version of the index format) of every entry."""
    information = await collection.index_information()
    return {
        name: {key: value for key, value in entry.items() if key != "v"}
        for name, entry in information.items()
    }


async def index_names(collection: AsyncCollection[Any]) -> list[str]:
    """The sorted names of the indexes of `collection`, without `_id_`."""
    return sorted(
        name for name in await index_state(collection) if name != ID_INDEX
    )


class IndexCommandLog(monitoring.CommandListener):
    """`commands` holds `("createIndexes", [names])` and
    `("dropIndexes", name)` for each command that was started."""

    def __init__(self) -> None:
        self.commands: list[tuple[str, Any]] = []

    def clear(self) -> None:
        """Forget what was seen so far (the set-up of the test)."""
        self.commands.clear()

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == CREATE:
            names = [item["name"] for item in event.command["indexes"]]
            self.commands.append((CREATE, names))
        elif event.command_name == DROP:
            self.commands.append((DROP, event.command["index"]))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass
