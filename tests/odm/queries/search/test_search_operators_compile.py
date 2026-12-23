"""What the Atlas Search operators of `beanie.search` compile to, and the
arguments checked where the operator is built (docs/odm/atlas-search.md)."""

import pytest

from beanie import Document, search
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.unit


class Article(Document):
    string: str = ""


@pytest.fixture
async def database():
    async with init(Article) as database:
        yield database


def test_text_compiles_with_field_path(database):
    assert search.SearchText("hello", path=Article.string).compile() == {
        "text": {"query": "hello", "path": "string"}
    }


def test_text_accepts_several_paths_and_fuzzy(database):
    operator = search.SearchText(
        "hello",
        path=[Article.string, "other"],
        fuzzy={"maxEdits": 1},
    )
    assert operator.compile() == {
        "text": {
            "query": "hello",
            "path": ["string", "other"],
            "fuzzy": {"maxEdits": 1},
        }
    }


def test_phrase_compiles_with_slop(database):
    assert search.Phrase("a b", path="body", slop=2).compile() == {
        "phrase": {"query": "a b", "path": "body", "slop": 2}
    }


def test_autocomplete_compiles(database):
    assert search.Autocomplete("he", path="title").compile() == {
        "autocomplete": {"query": "he", "path": "title"}
    }


def test_compound_compiles_nested_operators_and_raw_dicts(database):
    operator = search.Compound(
        must=[search.SearchText("a", path="title")],
        should=[{"text": {"query": "b", "path": "body"}}],
        must_not=[search.Phrase("c d", path="body")],
        filters=[search.Compound(must=[search.SearchText("e", path="tag")])],
        minimum_should_match=1,
    )
    assert operator.compile() == {
        "compound": {
            "must": [{"text": {"query": "a", "path": "title"}}],
            "should": [{"text": {"query": "b", "path": "body"}}],
            "mustNot": [{"phrase": {"query": "c d", "path": "body"}}],
            "filter": [
                {
                    "compound": {
                        "must": [{"text": {"query": "e", "path": "tag"}}]
                    }
                }
            ],
            "minimumShouldMatch": 1,
        }
    }


def test_compound_omits_empty_clauses(database):
    assert search.Compound(
        must=[search.SearchText("a", path="t")]
    ).compile() == {
        "compound": {"must": [{"text": {"query": "a", "path": "t"}}]}
    }


# -- the arguments are checked where the operator is built (BEANI-2302) ----


@pytest.mark.parametrize(
    "build",
    [
        lambda: search.SearchText(42, path="a"),
        lambda: search.SearchText(None, path="a"),
        lambda: search.SearchText("", path="a"),
        lambda: search.SearchText([], path="a"),
        lambda: search.Autocomplete(["a", 1], path="x"),
        lambda: search.SearchText("x", path=None),
        lambda: search.SearchText("x", path=""),
        lambda: search.SearchText("x", path=[]),
        lambda: search.SearchText("x", path=["a", ""]),
        lambda: search.Phrase("x", path="a", slop="a"),
        lambda: search.Phrase("x", path="a", slop=-1),
        lambda: search.Phrase("x", path="a", slop=True),
        lambda: search.SearchText("x", path="a", fuzzy="yes"),
        lambda: search.SearchText("x", path="a", fuzzy={"maxEditz": 1}),
        lambda: search.SearchText("x", path="a", fuzzy={"maxEdits": 3}),
        lambda: search.Autocomplete("x", path="a", fuzzy={"prefixLength": -1}),
        lambda: search.Compound(must="abc"),
        lambda: search.Compound(must=[42]),
        lambda: search.Compound(should=[{"a": 1}], minimum_should_match="2"),
        lambda: search.Compound(should=[{"a": 1}], minimum_should_match=-1),
    ],
)
def test_a_wrong_argument_is_a_query_error_with_a_hint(database, build):
    with pytest.raises(QueryError) as raised:
        build()
    assert raised.value.beanie_hint


def test_good_arguments_still_compile(database):
    assert search.SearchText("cat", path=["a", "b"]).compile() == {
        "text": {"query": "cat", "path": ["a", "b"]}
    }
    assert (
        search.Phrase("a b", path="t", slop=0).compile()["phrase"]["slop"] == 0
    )
    fuzzy = {"maxEdits": 2, "prefixLength": 1, "maxExpansions": 10}
    assert (
        search.Autocomplete(["a"], path="t", fuzzy=fuzzy).compile()[
            "autocomplete"
        ]["fuzzy"]
        == fuzzy
    )
    both = search.Compound(
        must=[search.SearchText("a", path="t")],
        should=[{"text": {"query": "b", "path": "t"}}],
        minimum_should_match=1,
    ).compile()
    assert both["compound"]["minimumShouldMatch"] == 1
