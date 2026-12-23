"""`vector_search()` against a real Atlas Search server (docs/odm/
vector-search.md): the nearest rows come first, the score is read with
`VectorSearchScore()`, a find filter limits the rows the search looks at, and
`find_similar()` leaves the document itself out. Needs
`mongodb/mongodb-atlas-local`."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.fields import VectorIndex, VectorSearchScore
from tests.support.database import init, require_atlas_search
from tests.support.search import eventually

pytestmark = [pytest.mark.feature, pytest.mark.atlas]


class Shoe(Document):
    name: str
    category: str
    embedding: list[float]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="integration_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["category"],
            )
        ]


class ScoredShoe(BaseModel):
    name: str
    score: float = VectorSearchScore()


@pytest.fixture
async def database():
    await require_atlas_search()
    async with init(Shoe, wait_for_search_indexes=True) as database:
        await Shoe.insert_many(
            [
                Shoe(name="a", category="x", embedding=[1.0, 0.0, 0.0]),
                Shoe(name="b", category="x", embedding=[0.0, 1.0, 0.0]),
                Shoe(name="c", category="y", embedding=[0.9, 0.1, 0.0]),
                Shoe(name="d", category="x", embedding=[0.5, 0.5, 0.0]),
            ]
        )
        yield database


async def test_the_nearest_rows_come_first_with_a_score(database):
    results = await eventually(
        lambda: (
            Shoe.vector_search(
                [1.0, 0.0, 0.0],
                path=Shoe.embedding,
                limit=2,
                num_candidates=10,
            )
            .project(ScoredShoe)
            .to_list()
        ),
        lambda rows: len(rows) == 2,
        "the vector index did not see the documents",
    )

    assert [r.name for r in results] == ["a", "c"]
    assert results[0].score > results[1].score


async def test_a_find_filter_limits_the_rows_the_search_looks_at(database):
    filtered = await eventually(
        lambda: (
            Shoe.find(Shoe.category == "y")
            .vector_search(
                [1.0, 0.0, 0.0],
                path=Shoe.embedding,
                limit=5,
                num_candidates=10,
            )
            .to_list()
        ),
        lambda rows: len(rows) == 1,
        "the vector index did not see the documents",
    )

    assert [r.name for r in filtered] == ["c"]


async def test_find_similar_leaves_the_document_itself_out(database):
    target = await Shoe.find_one(Shoe.name == "a")

    found = await eventually(
        lambda: target.find_similar(limit=2).to_list(),
        lambda rows: len(rows) == 2,
        "the vector index did not see the documents",
    )

    assert [d.name for d in found] == ["c", "d"]
