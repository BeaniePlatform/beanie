"""What a search query refuses (docs/odm/atlas-search.md, docs/odm/
vector-search.md): a second `vector_search()` and the first keeps the folded
filter in its stage; a write on a search query; several search indexes with no
default; a filter branch the vector index does not list; a vector that cannot
be read."""

from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import (
    QueryError,
    SearchIndexNotFoundError,
    VectorFilterNotAllowedError,
)
from beanie.fields import SearchIndex, VectorIndex
from beanie.operators import Or
from tests.support.database import init

pytestmark = pytest.mark.contract


class MoveDoc(Document):
    title: str = ""
    cat: str = "x"
    embedding: list[float] = [0.0, 0.0]

    class Settings:
        search_indexes = [
            VectorIndex(
                name="modules_vec",
                path="embedding",
                dimensions=2,
                similarity="cosine",
                filters=["cat"],
            )
        ]


class TwoIndexDoc(Document):
    title: str = ""

    class Settings:
        search_indexes = [
            SearchIndex(name="first", fields={"title": {"type": "string"}}),
            SearchIndex(name="second", fields={"title": {"type": "string"}}),
        ]


@pytest.fixture
async def registered():
    async with init(
        MoveDoc, TwoIndexDoc, skip_search_indexes=True
    ) as database:
        await MoveDoc(title="a", cat="x").insert()
        await MoveDoc(title="b", cat="y").insert()
        yield database


def test_a_second_vector_search_is_refused_and_the_first_keeps_its_filter(
    registered,
):
    first = MoveDoc.find(MoveDoc.cat == "x").vector_search(
        [1.0, 0.0], path="embedding", limit=1
    )
    stage = first.build_aggregation_pipeline()[0]["$vectorSearch"]
    assert stage["filter"] == {"cat": "x"}
    with pytest.raises(QueryError) as caught:
        first.vector_search([0.0, 1.0], path="embedding", limit=2)
    assert "already called" in str(caught.value)


async def test_a_write_on_a_search_query_is_refused(registered):
    query = MoveDoc.find(MoveDoc.cat == "x").vector_search(
        [1.0, 0.0], path="embedding", limit=1
    )
    with pytest.raises(QueryError) as caught:
        await query.delete()
    assert "search" in str(caught.value)


def test_several_search_indexes_without_a_default_ask_for_index(registered):
    with pytest.raises(SearchIndexNotFoundError) as caught:
        TwoIndexDoc.find().search({"text": {"query": "a", "path": "title"}})
    assert "none is named 'default'" in str(caught.value)


def test_a_filter_branch_of_an_or_is_checked_against_the_vector_filters(
    registered,
):
    query = MoveDoc.find(Or(MoveDoc.cat == "x", MoveDoc.title == "b"))
    with pytest.raises(VectorFilterNotAllowedError) as caught:
        query.vector_search([1.0, 0.0], path="embedding", limit=1)
    assert "title" in str(caught.value)


class NoDimension:
    def __iter__(self):
        raise TypeError("iteration over a 0-d array")


def test_a_vector_that_cannot_be_iterated_is_refused(registered):
    vector: Any = NoDimension()
    with pytest.raises(QueryError) as caught:
        MoveDoc.find().vector_search(vector, path="embedding", limit=1)
    assert "no dimension" in str(caught.value)


def test_an_element_that_is_no_number_is_refused(registered):
    vector: Any = [object(), 0.0]
    with pytest.raises(QueryError) as caught:
        MoveDoc.find().vector_search(vector, path="embedding", limit=1)
    assert "element 0 is object" in str(caught.value)
