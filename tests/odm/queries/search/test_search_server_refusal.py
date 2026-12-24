"""What a server that cannot run a search stage answers: a plain MongoDB has
no Atlas Search, and `$rankFusion` needs MongoDB 8.1. Both are a
`SearchNotSupportedError` that says what the server lacks and what to use,
not "operation failed (code ...)" (docs/odm/atlas-search.md,
docs/odm/hybrid-search.md). A search index with nothing to map is refused with
a Beanie error and a hint.

This module imports the private `explaining_search_refusal` on purpose, as a
justified exception: that pure matcher is the only place that decides, from the
code of the failure and the stages of the pipeline, whether a refusal is
explained. A real plain server always answers code 31082, so the other
combinations of stage and code (a `$search` stage with another code, code
31082 with no search stage in the pipeline, code 224 with no `$rankFusion`
stage) cannot be reached through the public API; the tests below pin each
combination by calling the matcher itself."""

import pytest
from pymongo.errors import OperationFailure

from beanie import Document, search
from beanie._odm.queries.commands import explaining_search_refusal
from beanie.exceptions import SearchDefinitionError, SearchNotSupportedError
from beanie.fields import SearchIndex
from tests.support.database import (
    init,
    require_plain_server,
    require_server_below,
)

pytestmark = pytest.mark.unit


class Article(Document):
    title: str = ""


def words():
    return search.SearchText("cat", path=Article.title)


def keyword_leg():
    return Article.search(words())


def semantic_leg():
    return Article.find().search(search.SearchText("dog", path=Article.title))


READS = {
    "to_list": lambda query: query.to_list(),
    "count": lambda query: query.count(),
    "exists": lambda query: query.exists(),
    "first_or_none": lambda query: query.first_or_none(),
}


@pytest.fixture
async def plain_server():
    await require_plain_server()
    async with init(Article) as database:
        yield database


@pytest.mark.parametrize("read", READS)
async def test_a_plain_server_says_it_has_no_atlas_search(plain_server, read):
    with pytest.raises(SearchNotSupportedError) as caught:
        await READS[read](Article.search(words()))

    assert "needs Atlas Search" in str(caught.value)
    assert "code" not in str(caught.value)
    assert "mongodb-atlas-local" in caught.value.beanie_hint
    assert caught.value.beanie_code == "search_not_supported"
    assert caught.value.__cause__ is not None


async def test_a_plain_server_refuses_a_rank_fusion_the_same_way(plain_server):
    await require_server_below(plain_server.client, (8, 1))
    fused = Article.rank_fusion(
        limit=3, keyword=keyword_leg(), other=semantic_leg()
    )

    with pytest.raises(SearchNotSupportedError) as caught:
        await fused.to_list()

    assert "rank_fusion() needs MongoDB 8.1 or newer" in str(caught.value)
    assert "code" not in str(caught.value)
    assert "8.1" in caught.value.beanie_hint


async def test_a_failure_that_is_not_a_missing_search_stays_a_driver_error(
    plain_server,
):
    with pytest.raises(OperationFailure) as caught:
        await Article.aggregate([{"$bogusStage": {}}]).to_list()

    assert not isinstance(caught.value, SearchNotSupportedError)


REFUSALS = {
    "a search stage with another code": ([{"$search": {}}], 2),
    "a code of a missing search with no search stage": (
        [{"$match": {}}],
        31082,
    ),
    "the code of a missing rank fusion with no such stage": (
        [{"$search": {}}],
        224,
    ),
    "unrecognized stage code with no search stage": (
        [{"$match": {}}],
        40324,
    ),
}


@pytest.mark.parametrize("name", REFUSALS)
def test_a_refusal_is_explained_only_for_the_stage_and_the_code_together(
    name,
):
    stages, code = REFUSALS[name]
    failure = OperationFailure("the server said no", code=code)

    with (
        pytest.raises(OperationFailure) as caught,
        explaining_search_refusal(stages),
    ):
        raise failure

    assert caught.value is failure


LEGACY_REFUSALS: dict[str, tuple[list[dict[str, object]], int, str]] = {
    "search on 6.0/7.0": ([{"$search": {}}], 6047401, "needs Atlas Search"),
    "vectorSearch on 7.0": (
        [{"$vectorSearch": {}}],
        6047401,
        "needs Atlas Search",
    ),
    "vectorSearch on 6.0": (
        [{"$vectorSearch": {}}],
        40324,
        "needs Atlas Search",
    ),
    "rankFusion on 6.0/7.0": (
        [{"$rankFusion": {}}],
        40324,
        "rank_fusion() needs MongoDB 8.1 or newer",
    ),
}


@pytest.mark.parametrize("name", LEGACY_REFUSALS)
def test_legacy_server_refusal_codes_are_explained(name):
    stages, code, expected = LEGACY_REFUSALS[name]
    failure = OperationFailure("the server said no", code=code)

    with (
        pytest.raises(SearchNotSupportedError) as caught,
        explaining_search_refusal(stages),
    ):
        raise failure

    assert expected in str(caught.value)
    assert caught.value.__cause__ is failure


def test_a_search_index_with_no_fields_and_no_dynamic_is_a_beanie_error():
    with pytest.raises(SearchDefinitionError) as caught:
        SearchIndex(name="empty")

    assert str(caught.value) == (
        "SearchIndex needs dynamic=True or at least one entry in fields"
    )
    assert (
        caught.value.beanie_hint
        == "Set dynamic=True or list at least one field in fields."
    )


def test_a_search_index_with_a_field_or_dynamic_is_accepted():
    assert SearchIndex(name="mapped", fields={"title": {"type": "string"}})
    assert SearchIndex(name="open", dynamic=True)
