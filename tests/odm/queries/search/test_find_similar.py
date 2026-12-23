"""`find_similar()` on a document builds a vector search that leaves the
document itself out (docs/odm/vector-search.md, "Find similar")."""

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError, VectorIndexNotFoundError
from beanie.fields import VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.feature


class MetaPart(BaseModel):
    embedding: list[float] | None = None


class NestedSimilarDoc(Document):
    meta: MetaPart = MetaPart()

    class Settings:
        search_indexes = [
            VectorIndex(
                name="nested_similar_index",
                path="meta.embedding",
                dimensions=3,
                similarity="cosine",
            )
        ]


class Vehicle(Document):
    embedding: list[float] | None = None

    class Settings:
        is_root = True
        search_indexes = [
            VectorIndex(
                name="vehicle_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["_class_id"],
            )
        ]


class Car(Vehicle):
    pass


class SimilarDoc(Document):
    name: str
    category: str = "misc"
    embedding: list[float] | None = None

    class Settings:
        search_indexes = [
            VectorIndex(
                name="similar_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["category"],
            )
        ]


class TwoVectorsDoc(Document):
    title_embedding: list[float] | None = None
    body_embedding: list[float] | None = None

    class Settings:
        search_indexes = [
            VectorIndex(
                name="title_index",
                path="title_embedding",
                dimensions=3,
                similarity="cosine",
            ),
            VectorIndex(
                name="body_index",
                path="body_embedding",
                dimensions=3,
                similarity="cosine",
            ),
        ]


@pytest.fixture
async def models():
    async with init(
        SimilarDoc,
        TwoVectorsDoc,
        NestedSimilarDoc,
        Vehicle,
        Car,
        skip_search_indexes=True,
    ) as database:
        yield database


async def test_find_similar_builds_vector_search_without_the_document_itself(
    models,
):
    doc = SimilarDoc(name="a", embedding=[0.1, 0.2, 0.3])
    await doc.insert()

    query = doc.find_similar(limit=5)

    assert query.aggregation_pipeline == [
        {
            "$vectorSearch": {
                "index": "similar_index",
                "path": "embedding",
                "queryVector": [0.1, 0.2, 0.3],
                "exact": True,
                "limit": 6,
            }
        },
        {"$match": {"_id": {"$ne": doc.id}}},
        {"$limit": 5},
    ]


async def test_find_similar_passes_num_candidates_through(models):
    doc = SimilarDoc(name="a", embedding=[0.1, 0.2, 0.3])
    await doc.insert()

    stage = doc.find_similar(limit=5, num_candidates=50).aggregation_pipeline[
        0
    ]["$vectorSearch"]

    assert stage["numCandidates"] == 50
    assert "exact" not in stage


async def test_find_similar_needs_a_path_when_several_vector_indexes(models):
    doc = TwoVectorsDoc(
        title_embedding=[0.1, 0.2, 0.3], body_embedding=[0.3, 0.2, 0.1]
    )
    await doc.insert()

    with pytest.raises(ValueError, match="path"):
        doc.find_similar(limit=3)

    stage = doc.find_similar(
        path=TwoVectorsDoc.body_embedding, limit=3
    ).aggregation_pipeline[0]["$vectorSearch"]
    assert stage["index"] == "body_index"
    assert stage["queryVector"] == [0.3, 0.2, 0.1]


async def test_find_similar_unknown_path_raises(models):
    doc = SimilarDoc(name="a", embedding=[0.1, 0.2, 0.3])
    await doc.insert()

    with pytest.raises(VectorIndexNotFoundError):
        doc.find_similar(path="nope", limit=3)


async def test_find_similar_without_a_stored_vector_raises(models):
    doc = SimilarDoc(name="a")
    await doc.insert()

    with pytest.raises(ValueError, match="no stored vector"):
        doc.find_similar(limit=3)


def test_find_similar_reads_a_vector_at_a_nested_path(models):
    vector = [1.0, 2.0, 3.0]
    doc = NestedSimilarDoc(meta=MetaPart(embedding=vector))

    stage = doc.find_similar(limit=2).aggregation_pipeline[0]["$vectorSearch"]
    assert stage["queryVector"] == vector


def test_find_similar_says_no_vector_when_the_nested_place_is_empty(models):
    with pytest.raises(QueryError) as caught:
        NestedSimilarDoc(meta=MetaPart()).find_similar(limit=2)

    assert "meta.embedding" in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_find_similar_refuses_a_limit_below_one(models, limit):
    with pytest.raises(QueryError) as caught:
        Vehicle(embedding=[1.0, 2.0, 3.0]).find_similar(limit=limit)

    assert "limit" in str(caught.value)
    assert caught.value.beanie_hint


def test_find_similar_stays_in_its_own_class_by_default(models):
    stage = (
        Vehicle(embedding=[1.0, 2.0, 3.0])
        .find_similar(limit=2)
        .aggregation_pipeline[0]["$vectorSearch"]
    )

    assert stage["filter"] == {
        "$and": [{}, {"_class_id": {"$in": ["Vehicle", None]}}]
    }


def test_find_similar_with_children_reaches_the_child_classes(models):
    stage = (
        Vehicle(embedding=[1.0, 2.0, 3.0])
        .find_similar(limit=2, with_children=True)
        .aggregation_pipeline[0]["$vectorSearch"]
    )

    clauses = stage["filter"]["$and"]
    assert len(clauses) == 2
    assert clauses[0] == {}
    assert set(clauses[1]["_class_id"]["$in"]) == {
        "Vehicle",
        "Vehicle.Car",
        None,
    }


async def test_find_similar_allows_num_candidates_equal_to_limit(models):
    doc = SimilarDoc(name="a", embedding=[0.1, 0.2, 0.3])
    await doc.insert()

    query = doc.find_similar(limit=5, num_candidates=5)
    stage = query.aggregation_pipeline[0]["$vectorSearch"]

    assert stage["limit"] == 6
    assert stage["numCandidates"] == 6
    assert "exact" not in stage
    assert query.aggregation_pipeline[-1] == {"$limit": 5}

    with pytest.raises(QueryError) as caught:
        doc.find_similar(limit=5, num_candidates=4)
    assert "num_candidates" in str(caught.value)
    assert "5" in str(caught.value)
    assert caught.value.beanie_hint
