"""The scope options of the search entries (docs/odm/vector-search.md, "Filter
before the search"; the soft delete and inheritance pages): a soft delete model
adds `_deleted_at: None` to the filter of `$vectorSearch` and a `$match` after
`$search`, unless `with_deleted=True`; a class of a family is searched inside
its class, or with its children with `with_children=True`."""

import pytest

from beanie import Document
from beanie.fields import SearchIndex, VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.feature

TEXT = {"text": {"query": "a", "path": "title"}}
VECTOR = [1.0, 0.0, 0.0]


class Soft(Document):
    title: str = ""
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        use_soft_delete = True
        search_indexes = [
            SearchIndex(name="default", dynamic=True),
            VectorIndex(
                name="vec",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["_deleted_at"],
            ),
        ]


class Vehicle(Document):
    title: str = ""
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        is_root = True
        search_indexes = [
            SearchIndex(name="default", dynamic=True),
            VectorIndex(
                name="vec",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["_class_id"],
            ),
        ]


class Car(Vehicle):
    pass


class Truck(Vehicle):
    pass


@pytest.fixture
async def database():
    async with init(Soft, Vehicle, Car, Truck, skip_search_indexes=True) as db:
        yield db


def vector_filter(query):
    return query.build_aggregation_pipeline()[0]["$vectorSearch"].get("filter")


def test_a_soft_delete_vector_search_leaves_the_deleted_out(database):
    query = Soft.vector_search(VECTOR, path="embedding", limit=2)

    assert vector_filter(query) == {"$and": [{}, {"_deleted_at": None}]}


def test_with_deleted_a_vector_search_has_no_scope_filter(database):
    query = Soft.vector_search(
        VECTOR, path="embedding", limit=2, with_deleted=True
    )

    assert vector_filter(query) is None


def test_a_soft_delete_search_adds_a_match_after_the_stage(database):
    pipeline = Soft.search(TEXT).build_aggregation_pipeline()

    assert list(pipeline[0]) == ["$search"]
    assert pipeline[1] == {"$match": {"$and": [{}, {"_deleted_at": None}]}}


def test_with_deleted_a_search_has_no_match(database):
    pipeline = Soft.search(
        TEXT, with_deleted=True
    ).build_aggregation_pipeline()

    assert [list(stage) for stage in pipeline] == [["$search"]]


def test_a_class_of_a_family_is_searched_inside_its_class(database):
    query = Car.vector_search(VECTOR, path="embedding", limit=2)

    assert vector_filter(query) == {"$and": [{}, {"_class_id": "Vehicle.Car"}]}


def test_with_children_a_root_search_reaches_the_child_classes(database):
    query = Vehicle.vector_search(
        VECTOR, path="embedding", limit=2, with_children=True
    )

    assert vector_filter(query) == {
        "$and": [
            {},
            {
                "_class_id": {
                    "$in": ["Vehicle", "Vehicle.Car", "Vehicle.Truck", None]
                }
            },
        ]
    }


def test_a_family_search_matches_the_class_after_the_stage(database):
    own = Car.search(TEXT).build_aggregation_pipeline()
    wide = Vehicle.search(
        TEXT, with_children=True
    ).build_aggregation_pipeline()

    assert own[1] == {"$match": {"$and": [{}, {"_class_id": "Vehicle.Car"}]}}
    assert wide[1] == {
        "$match": {
            "$and": [
                {},
                {
                    "_class_id": {
                        "$in": [
                            "Vehicle",
                            "Vehicle.Car",
                            "Vehicle.Truck",
                            None,
                        ]
                    }
                },
            ]
        }
    }
