"""A vector search of a soft delete model filters on the mark (rows D12,
D13), and the declaration in `Settings.search_indexes` stays as written. That
init adds the stored key of the mark to the filters of every vector index
(also of `AutoEmbedIndex` and `Vector` annotations) cannot be seen from outside
without Atlas: see finding F13 of the report, those tests wait."""

from contextlib import suppress

import pytest
from pymongo import monitoring

from beanie import Document
from beanie.exceptions import SearchNotSupportedError
from beanie.fields import VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.feature


class SoftVector(Document):
    title: str = ""
    category: str = "misc"
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        use_soft_delete = True
        search_indexes = [
            VectorIndex(
                name="plain",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            ),
            VectorIndex(
                name="with_filters",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["category"],
            ),
            VectorIndex(
                name="already",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["_deleted_at"],
            ),
        ]


class AggregateLog(monitoring.CommandListener):
    """A real command listener of the driver: the pipelines of the
    `aggregate` commands that go to the database of the running test."""

    def __init__(self) -> None:
        self.database: str | None = None
        self.pipelines: list[list] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if (
            event.database_name == self.database
            and event.command_name == "aggregate"
        ):
            self.pipelines.append(list(event.command["pipeline"]))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


log = AggregateLog()
monitoring.register(log)


@pytest.fixture
async def models():
    async with init(
        SoftVector,
        skip_search_indexes=True,
    ) as database:
        yield database


def test_the_declaration_in_settings_is_not_changed_in_place(models):
    declared = SoftVector.Settings.search_indexes
    assert declared[0].filters == []
    assert declared[1].filters == ["category"]


async def test_vector_search_on_a_soft_delete_model_filters_the_mark(models):
    log.database = models.name
    log.pipelines.clear()
    query = SoftVector.vector_search(
        [0.1, 0.2, 0.3], path="embedding", limit=3
    )
    # the test server has no Atlas search: only the command that is sent
    with suppress(SearchNotSupportedError):
        await query.to_list()
    stage = log.pipelines[0][0]["$vectorSearch"]
    assert stage["filter"] == {"$and": [{}, {"_deleted_at": None}]}
