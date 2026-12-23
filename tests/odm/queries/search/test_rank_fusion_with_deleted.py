"""`rank_fusion(with_deleted=True)` (docs/odm/hybrid-search.md, "Rows marked as
deleted"): the option reaches every search of the fusion, so the rows marked as
deleted come back, and not only the outer filter of the fusion goes away. A
search keeps its own criteria. The pipeline is read with `to_pipeline()`."""

import pytest

from beanie import Document, search
from beanie.fields import SearchIndex, VectorIndex
from tests.support.database import init

pytestmark = pytest.mark.feature

VECTOR = [1.0, 0.0, 0.0]
KEYWORD = search.SearchText("running", path="title")


class Shoe(Document):
    title: str = ""
    brand: str = ""
    embedding: list[float] = [0.0, 0.0, 0.0]

    class Settings:
        use_soft_delete = True
        search_indexes = [
            SearchIndex(name="default", dynamic=True),
            VectorIndex(
                name="shoe_vec",
                path="embedding",
                dimensions=3,
                similarity="cosine",
                filters=["_deleted_at", "brand"],
            ),
        ]


@pytest.fixture
async def database():
    async with init(Shoe, skip_search_indexes=True) as database:
        yield database


def fusion(**options):
    return Shoe.rank_fusion(
        semantic=Shoe.find(Shoe.brand == "acme").vector_search(
            VECTOR, path="embedding", limit=3
        ),
        keyword=Shoe.search(KEYWORD),
        limit=3,
        **options,
    )


def legs(query):
    stage = query.to_pipeline()[0]["$rankFusion"]
    return stage["input"]["pipelines"]


def test_without_the_option_every_search_leaves_the_deleted_rows_out(database):
    pipelines = legs(fusion())

    assert pipelines["semantic"][0]["$vectorSearch"]["filter"] == {
        "$and": [{"brand": "acme"}, {"_deleted_at": None}]
    }
    assert pipelines["keyword"][1] == {
        "$match": {"$and": [{}, {"_deleted_at": None}]}
    }


def test_with_deleted_the_vector_search_keeps_its_criteria_and_the_mark_goes(
    database,
):
    pipelines = legs(fusion(with_deleted=True))

    assert pipelines["semantic"][0]["$vectorSearch"]["filter"] == {
        "brand": "acme"
    }


def test_with_deleted_the_text_search_has_no_match_for_the_mark(database):
    pipelines = legs(fusion(with_deleted=True))

    assert [list(stage) for stage in pipelines["keyword"]] == [["$search"]]


def test_with_deleted_no_search_names_the_mark_anywhere(database):
    assert "_deleted_at" not in str(legs(fusion(with_deleted=True)))


def test_a_search_made_for_the_deleted_rows_stays_as_it_is(database):
    query = Shoe.rank_fusion(
        semantic=Shoe.vector_search(
            VECTOR, path="embedding", limit=3, with_deleted=True
        ),
        keyword=Shoe.search(KEYWORD, with_deleted=True),
        limit=3,
        with_deleted=True,
    )

    pipelines = legs(query)

    assert "filter" not in pipelines["semantic"][0]["$vectorSearch"]
    assert [list(stage) for stage in pipelines["keyword"]] == [["$search"]]


def test_the_chain_form_with_deleted_reaches_the_searches_too(database):
    query = Shoe.find_all(with_deleted=True).rank_fusion(
        {
            "semantic": Shoe.vector_search(VECTOR, path="embedding", limit=3),
            "keyword": Shoe.search(KEYWORD),
        },
        limit=3,
    )

    assert "_deleted_at" not in str(legs(query))


def test_the_searches_of_the_call_are_not_changed(database):
    semantic = Shoe.vector_search(VECTOR, path="embedding", limit=3)
    before = semantic.to_pipeline()

    Shoe.rank_fusion(
        semantic=semantic,
        keyword=Shoe.search(KEYWORD),
        limit=3,
        with_deleted=True,
    )

    assert semantic.to_pipeline() == before
