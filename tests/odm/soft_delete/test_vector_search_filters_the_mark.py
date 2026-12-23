"""A vector search on a model with soft delete leaves the marked documents
out: the `$vectorSearch` stage of the command sent to the server filters on
the stored deleted key. The test server has no Atlas search, so the server
refuses the command; the filter is read from the `started` event of the
driver, which carries the full command before the server answers."""

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.exceptions import SearchNotSupportedError
from beanie.fields import VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.contract


class SoftVectorNote(Document):
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        use_soft_delete = True
        search_indexes = [
            VectorIndex(
                name="embedding_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class StartedCommands(monitoring.CommandListener):
    def __init__(self) -> None:
        self.commands: list[monitoring.CommandStartedEvent] = []
        self.recording = True

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if self.recording:
            self.commands.append(event)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


async def test_a_vector_search_filters_the_stored_deleted_key():
    listener = StartedCommands()
    # pymongo gives a registered listener to every client made afterwards,
    # so the client that `init` makes reports its commands here
    monitoring.register(listener)
    try:
        async with init(SoftVectorNote, skip_search_indexes=True):
            with pytest.raises(SearchNotSupportedError) as exc_info:
                await SoftVectorNote.vector_search(
                    [0.1, 0.2, 0.3], path="embedding", limit=3
                ).to_list()
            assert "$vectorSearch" in str(exc_info.value)
            assert exc_info.value.beanie_hint is not None
            assert "Atlas" in exc_info.value.beanie_hint
    finally:
        listener.recording = False
    stages = [
        event.command["pipeline"][0]["$vectorSearch"]
        for event in listener.commands
        if event.command_name == "aggregate"
    ]
    assert len(stages) == 1
    assert stages[0]["filter"] == {"$and": [{}, {"_deleted_at": None}]}
