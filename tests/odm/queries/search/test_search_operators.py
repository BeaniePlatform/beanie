"""The Atlas Search operators of `beanie.search` (docs/odm/atlas-search.md):
`SearchText` is the text operator and is not the `$text` operator of
`beanie.operators`; a path may be an object; a compound with no clause is
refused when it is made."""

import pytest

from beanie import operators, search
from beanie.exceptions import QueryError

pytestmark = pytest.mark.unit


def test_the_atlas_search_operator_is_search_text():
    operator = search.SearchText("cat", path="title")
    assert operator.compile() == {"text": {"query": "cat", "path": "title"}}


def test_the_text_operator_of_find_is_the_same_as_before():
    assert operators.Text("cat").query["$text"]["$search"] == "cat"
    assert operators.Text is not search.SearchText


def test_search_text_is_in_the_family_of_search_operators():
    assert isinstance(search.SearchText("a", path="t"), search.SearchOperator)


def test_a_path_that_is_an_object_is_kept_as_it_is():
    path = {"wildcard": "*"}
    compiled = search.SearchText("x", path=path).compile()
    assert compiled == {"text": {"query": "x", "path": {"wildcard": "*"}}}


def test_a_path_with_a_multi_analyzer_is_kept():
    path = {"value": "title", "multi": "english"}
    assert search.Phrase("x", path=path).compile()["phrase"]["path"] == path


def test_a_list_of_names_and_objects_keeps_each():
    path = ["title", {"wildcard": "body*"}]
    assert search.SearchText("x", path=path).compile()["text"]["path"] == [
        "title",
        {"wildcard": "body*"},
    ]


def test_an_empty_object_is_not_a_path():
    with pytest.raises(QueryError) as caught:
        search.SearchText("x", path={})
    assert caught.value.beanie_hint


def test_a_compound_without_any_clause_is_refused():
    with pytest.raises(QueryError, match="clause") as caught:
        search.Compound()
    assert caught.value.beanie_hint


def test_a_compound_with_one_clause_works():
    inner = search.SearchText("x", path="title")
    assert search.Compound(must=[inner]).compile() == {
        "compound": {"must": [inner.compile()]}
    }
