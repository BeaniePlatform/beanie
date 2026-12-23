"""`with_deleted=True` on the class-level read methods (row D11, D12, D13):
get, count, distinct, aggregate, sum, avg, min, max, search, vector_search,
find_similar and rank_fusion. Like find, find_one, find_many and find_all
they leave deleted documents out unless it is set, and accept it on a model
without soft delete."""

from contextlib import suppress

import pytest
from pymongo import monitoring

from beanie import Document, search
from beanie.exceptions import SearchNotSupportedError
from beanie.fields import SearchIndex, VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.feature


class Pet(Document):
    name: str
    kind: str = "dog"
    age: int = 0
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        use_soft_delete = True
        search_indexes = [
            SearchIndex(name="pet_text", dynamic=True),
            VectorIndex(
                name="pet_vec",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["_deleted_at"],
            ),
        ]


class Rock(Document):
    name: str
    weight: int = 0


@pytest.fixture
async def database():
    async with init(Pet, Rock, skip_search_indexes=True) as database:
        yield database


@pytest.fixture
async def pets(database):
    rex = await Pet(name="rex", kind="dog", age=2).insert()
    await Pet(name="tom", kind="cat", age=4).insert()
    gone = await Pet(name="old", kind="bird", age=10).insert()
    await gone.delete()
    return rex, gone


async def test_get_hides_a_deleted_document_unless_asked(database, pets):
    _, gone = pets
    assert await Pet.get(gone.id) is None
    found = await Pet.get(gone.id, with_deleted=True)
    assert found is not None
    assert found.name == "old"
    assert found.beanie_state.deleted_at is not None


async def test_get_of_a_live_document_works_with_the_flag(database, pets):
    rex, _ = pets
    assert (await Pet.get(rex.id, with_deleted=True)).name == "rex"


async def test_count(database, pets):
    assert await Pet.count() == 2
    assert await Pet.count(with_deleted=True) == 3


async def test_distinct(database, pets):
    assert sorted(await Pet.distinct("kind")) == ["cat", "dog"]
    assert sorted(await Pet.distinct("kind", with_deleted=True)) == [
        "bird",
        "cat",
        "dog",
    ]


async def test_aggregate(database, pets):
    pipeline = [{"$group": {"_id": None, "n": {"$sum": 1}}}]
    assert (await Pet.aggregate(pipeline).to_list())[0]["n"] == 2
    rows = await Pet.aggregate(pipeline, with_deleted=True).to_list()
    assert rows[0]["n"] == 3


async def test_sum_avg_min_max(database, pets):
    assert await Pet.sum(Pet.age) == 6
    assert await Pet.sum(Pet.age, with_deleted=True) == 16
    assert await Pet.avg(Pet.age) == 3
    assert await Pet.max(Pet.age) == 4
    assert await Pet.max(Pet.age, with_deleted=True) == 10
    assert await Pet.min(Pet.age, with_deleted=True) == 2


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


def _walk(value):
    found = []
    if isinstance(value, dict):
        found.append(value)
        for item in value.values():
            found.extend(_walk(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_walk(item))
    return found


async def _pipeline_sent(query) -> list:
    """Run the query and give the pipeline that went to the server. The test
    server has no Atlas search, so the server may refuse the stage: only the
    command that was sent is looked at."""
    log.database = Pet.get_pymongo_collection().database.name
    log.pipelines.clear()
    with suppress(SearchNotSupportedError):
        await query.to_list()
    assert log.pipelines, "no aggregate command was sent"
    return log.pipelines[0]


async def _hides_deleted(query) -> bool:
    return {"_deleted_at": None} in _walk(await _pipeline_sent(query))


def _text():
    return search.SearchText("cat", path=Pet.name)


def _vector(**options):
    return Pet.vector_search(
        [0.1, 0.2, 0.3], path="embedding", limit=3, **options
    )


async def test_search_vector_search_and_rank_fusion_filter_deleted_documents(
    database,
):
    queries = [
        Pet.search(_text()),
        _vector(),
        Pet.rank_fusion(
            limit=3, keyword=Pet.search(_text()), semantic=_vector()
        ),
    ]
    for query in queries:
        assert await _hides_deleted(query)


async def test_search_vector_search_and_rank_fusion_take_the_flag(database):
    queries = [
        Pet.search(_text(), with_deleted=True),
        _vector(with_deleted=True),
        Pet.rank_fusion(
            limit=3,
            with_deleted=True,
            keyword=Pet.search(_text(), with_deleted=True),
            semantic=_vector(with_deleted=True),
        ),
    ]
    for query in queries:
        assert not await _hides_deleted(query)


async def test_find_similar_takes_the_flag(database):
    rex = await Pet(name="rex").insert()
    hidden = rex.find_similar(path="embedding", limit=2)
    shown = rex.find_similar(path="embedding", limit=2, with_deleted=True)
    assert await _hides_deleted(hidden)
    assert not await _hides_deleted(shown)


@pytest.mark.parametrize(
    "call",
    [
        lambda: Rock.count(with_deleted=True),
        lambda: Rock.get("a" * 24, with_deleted=True),
        lambda: Rock.distinct("name", with_deleted=True),
        lambda: Rock.aggregate([], with_deleted=True),
        lambda: Rock.sum(Rock.weight, with_deleted=True),
        lambda: Rock.avg(Rock.weight, with_deleted=True),
        lambda: Rock.max(Rock.weight, with_deleted=True),
        lambda: Rock.min(Rock.weight, with_deleted=True),
    ],
)
async def test_a_model_without_soft_delete_takes_the_flag(database, call):
    await Rock(name="r", weight=2).insert()
    result = call()
    if hasattr(result, "__await__"):
        await result  # never an error: the flag changes nothing here
