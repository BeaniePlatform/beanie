"""Contract tests for the experimental public surface of `beanie.platform.explore`."""

import pytest

import beanie.platform.explore as query_pkg
from beanie.exceptions import BeanieError
from beanie.platform.explore import (
    Cost,
    Limits,
    Param,
    Plan,
    Query,
    QueryStore,
    Recipe,
    RecipeBook,
    assess,
    builtin_recipes,
    parse_explain,
    parse_query,
    read_code,
    suggestion,
    to_python,
)
from beanie.platform.explore._store import ALL_COLLECTIONS

pytestmark = pytest.mark.contract

EXPECTED_EXPORTS = (
    "Cost",
    "Limits",
    "Param",
    "Plan",
    "Query",
    "QueryStore",
    "Recipe",
    "RecipeBook",
    "assess",
    "builtin_recipes",
    "parse_explain",
    "parse_query",
    "read_code",
    "suggestion",
    "to_python",
)


def test_public_all_matches_experimental_surface():
    assert tuple(sorted(query_pkg.__all__)) == EXPECTED_EXPORTS


def test_every_exported_name_reports_beanie_query_module():
    for name in EXPECTED_EXPORTS:
        obj = getattr(query_pkg, name)
        assert obj.__module__ == "beanie.platform.explore", (
            f"{name} reports __module__={obj.__module__!r}"
        )


def test_no_error_class_is_exported_from_beanie_query():
    exported_errors = [
        name
        for name in query_pkg.__all__
        if isinstance(getattr(query_pkg, name), type)
        and issubclass(getattr(query_pkg, name), BeanieError)
    ]
    assert exported_errors == []


def test_public_exports_are_working_implementations():
    parsed = read_code('frame("orders").limit(5)', limits=Limits())
    assert isinstance(parsed, Query)
    assert parsed.collection == "orders"
    assert parsed.pipeline == [{"$limit": 5}]
    assert to_python(parsed) == 'frame("orders").limit(5)'
    assert (
        parse_query({"collection": "orders", "pipeline": [{"$limit": 5}]})
        == parsed
    )

    book = builtin_recipes()
    assert isinstance(book, RecipeBook)
    top = book.get("top_values")
    assert isinstance(top, Recipe)
    assert top.params
    assert isinstance(top.params[0], Param)

    plan = parse_explain(
        {"queryPlanner": {"winningPlan": {"stage": "COLLSCAN"}}}
    )
    assert isinstance(plan, Plan)
    assert plan.scan == "collection"
    cost = assess(plan, documents=1_000, available=(), warn_at=500)
    assert isinstance(cost, Cost)
    assert cost.expensive is True

    store = QueryStore()
    assert store.names(user="alice", on=ALL_COLLECTIONS) == []
    assert (
        suggestion("flter", ("filter", "sort")) == "; did you mean 'filter'?"
    )
