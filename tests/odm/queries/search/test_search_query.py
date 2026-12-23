"""`search()` on a find query and on a document class builds the `$search`
stage first, then the filter of the query as a `$match` (docs/odm/
atlas-search.md): the index by name, the score field, sort, skip and limit."""

import pytest

from beanie import Document, search
from beanie.exceptions import SearchIndexNotFoundError
from beanie.fields import SearchIndex, SearchScore, VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.feature


class SearchPipelineDoc(Document):
    title: str
    body: str = ""
    category: str = "misc"
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        search_indexes = [
            SearchIndex(name="text_index", dynamic=True),
            VectorIndex(
                name="vec_index",
                path="embedding",
                dimensions=3,
                similarity="cosine",
            ),
        ]


class SearchPipelineResult(SearchPipelineDoc):
    score: float = SearchScore()


@pytest.fixture
async def model():
    async with init(SearchPipelineDoc, skip_search_indexes=True):
        yield SearchPipelineDoc


def test_search_builds_stage_as_first_pipeline_stage(model):
    query = model.find_all().search(search.SearchText("cat", path=model.title))

    assert query.build_aggregation_pipeline() == [
        {
            "$search": {
                "index": "text_index",
                "text": {"query": "cat", "path": "title"},
            }
        }
    ]


def test_search_accepts_a_raw_operator_dict(model):
    query = model.find_all().search(
        {"text": {"query": "cat", "path": "title"}}
    )

    assert query.build_aggregation_pipeline()[0] == {
        "$search": {
            "index": "text_index",
            "text": {"query": "cat", "path": "title"},
        }
    }


def test_search_keeps_find_filter_as_match_after_the_stage(model):
    query = model.find(model.category == "pets").search(
        search.SearchText("cat", path=model.title)
    )

    pipeline = query.build_aggregation_pipeline()

    assert "$search" in pipeline[0]
    assert pipeline[1] == {"$match": {"category": "pets"}}


def test_search_respects_sort_skip_and_limit(model):
    query = (
        model.find_all()
        .search(search.SearchText("cat", path=model.title))
        .skip(2)
        .limit(5)
    )

    assert query.build_aggregation_pipeline()[-2:] == [
        {"$skip": 2},
        {"$limit": 5},
    ]


def test_search_index_can_be_chosen_by_name(model):
    query = model.find_all().search(
        search.SearchText("cat", path=model.title), index="text_index"
    )

    assert query.build_aggregation_pipeline()[0]["$search"]["index"] == (
        "text_index"
    )


def test_search_unknown_declared_index_raises(model):
    with pytest.raises(SearchIndexNotFoundError):
        model.find_all().search(
            search.SearchText("cat", path=model.title), index="nope"
        )


def test_document_search_classmethod_delegates_to_find_all(model):
    query = model.search(search.SearchText("cat", path=model.title))

    assert query.build_aggregation_pipeline()[0]["$search"]["index"] == (
        "text_index"
    )


def test_score_field_is_added_after_the_stage(model):
    query = model.find_all(projection_model=SearchPipelineResult).search(
        search.SearchText("cat", path=model.title)
    )

    pipeline = query.build_aggregation_pipeline()

    assert pipeline[1] == {"$addFields": {"score": {"$meta": "searchScore"}}}
