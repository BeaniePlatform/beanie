"""The order of `find()` and `vector_search()` is not silent (docs/odm/
vector-search.md): a filter given before the search is folded into the stage,
a filter given after it is refused with a hint."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.feature


class Vec(Document):
    number: int = 0
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="v",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["number"],
            )
        ]


@pytest.fixture
async def inited():
    async with init(Vec, skip_search_indexes=True) as database:
        yield database


def test_find_before_vector_search_still_folds_the_filter_in(inited):
    stages = (
        Vec.find(Vec.number > 1)
        .vector_search([0.0, 0.0, 1.0], path="embedding", limit=3)
        .build_aggregation_pipeline()
    )
    assert stages[0]["$vectorSearch"]["filter"] == {"number": {"$gt": 1}}
    assert len(stages) == 1


def test_find_with_criteria_after_vector_search_is_refused_with_a_hint(inited):
    query = Vec.find_all().vector_search(
        [0.0, 0.0, 1.0], path="embedding", limit=3
    )
    with pytest.raises(QueryError, match="vector_search") as caught:
        query.find(Vec.number > 1)
    assert "before vector_search()" in caught.value.beanie_hint
    with pytest.raises(QueryError):
        query.find_many({"number": 1})


def test_find_without_criteria_after_vector_search_still_works(inited):
    query = Vec.find_all().vector_search(
        [0.0, 0.0, 1.0], path="embedding", limit=3
    )
    assert query.find(limit=2) is not None
    assert query.find(sort="number") is not None
