"""Unit tests for recipes: listing, hole filling, defaults, parameter checks,
describe, data round-trips, and saving expanded recipes."""

import json

import pytest

from beanie.exceptions import MalformedQueryError, RecipeError
from beanie.platform.explore._recipes import (
    Param,
    Recipe,
    RecipeBook,
    builtin_recipes,
)
from beanie.platform.explore._spec import parse_query
from beanie.platform.explore._store import (
    ALL_COLLECTIONS,
    EVERYONE,
    QueryStore,
)

pytestmark = pytest.mark.unit


def book() -> RecipeBook:
    return builtin_recipes()


def test_the_built_in_recipes_are_listed():
    names = book().names()
    assert names == sorted(
        [
            "top_values",
            "recent",
            "missing_rate",
            "numeric_summary",
            "percentiles",
            "per_period",
            "duplicates",
            "histogram",
            "type_mix",
            "sample_docs",
            "distinct_count",
        ]
    )


@pytest.mark.parametrize("name", builtin_recipes().names())
def test_every_recipe_expands_to_a_valid_query(name: str):
    recipes = builtin_recipes()
    query = recipes.expand(name, recipes.get(name).example)
    parsed = parse_query(query)
    assert parsed.collection == recipes.get(name).example["collection"]
    assert parsed.pipeline


def test_values_keep_their_type():
    query = book().expand(
        "top_values", {"collection": "orders", "field": "plan", "n": 3}
    )
    assert query["collection"] == "orders"
    assert {"$limit": 3} in query["pipeline"]
    assert query["pipeline"][0]["$group"]["_id"] == {"value": "$plan"}


def test_defaults_are_applied():
    query = book().expand(
        "top_values", {"collection": "orders", "field": "plan"}
    )
    assert {"$limit": 10} in query["pipeline"]


def test_holes_inside_strings_and_keys_are_filled():
    query = book().expand(
        "recent", {"collection": "orders", "field": "created_at"}
    )
    assert query["pipeline"][0] == {"$sort": {"created_at": -1}}
    query = book().expand(
        "missing_rate", {"collection": "orders", "field": "email"}
    )
    assert "$email" in json.dumps(query)


def test_unknown_recipes_suggest_a_close_one():
    with pytest.raises(
        MalformedQueryError, match="did you mean 'top_values'"
    ) as refused:
        book().expand("top_value", {})
    assert "top_values" in refused.value.beanie_hint


def test_missing_and_unknown_arguments():
    with pytest.raises(MalformedQueryError, match="needs 'field'") as missing:
        book().expand("top_values", {"collection": "orders"})
    assert "missing parameter" in missing.value.beanie_hint
    with pytest.raises(
        MalformedQueryError, match=r"no argument 'colour'"
    ) as unknown:
        book().expand(
            "top_values",
            {"collection": "orders", "field": "plan", "colour": 1},
        )
    assert "collection" in unknown.value.beanie_hint
    assert "field" in unknown.value.beanie_hint


def test_argument_types_are_checked():
    with pytest.raises(MalformedQueryError, match="integer") as bad_str:
        book().expand(
            "top_values",
            {"collection": "orders", "field": "plan", "n": "many"},
        )
    assert "whole number" in bad_str.value.beanie_hint
    with pytest.raises(MalformedQueryError, match="integer") as bad_bool:
        book().expand(
            "top_values", {"collection": "orders", "field": "plan", "n": True}
        )
    assert "whole number" in bad_bool.value.beanie_hint
    with pytest.raises(MalformedQueryError, match="unit") as bad_unit:
        book().expand(
            "per_period",
            {"collection": "orders", "field": "created_at", "unit": "decade"},
        )
    assert "day" in bad_unit.value.beanie_hint
    with pytest.raises(MalformedQueryError, match="field") as bad_field:
        book().expand("top_values", {"collection": "orders", "field": "$bad"})
    assert "without the $" in bad_field.value.beanie_hint


def test_recipes_describe_themselves():
    info = book().describe("top_values")
    assert info["name"] == "top_values"
    assert info["summary"]
    names = [param["name"] for param in info["params"]]
    assert names == ["collection", "field", "n"]
    assert info["params"][2]["default"] == 10
    json.dumps(info)


def test_recipes_are_data():
    custom = Recipe(
        "paid_orders",
        "paid orders for a customer",
        (Param("customer", "int", "customer id"),),
        {
            "collection": "orders",
            "pipeline": [
                {"$match": {"customer_id": "{customer}", "paid": True}}
            ],
        },
        example={"customer": 4, "collection": "orders"},
    )
    again = Recipe.from_dict(json.loads(json.dumps(custom.to_dict())))
    recipes = RecipeBook()
    recipes.add(again)
    query = recipes.expand("paid_orders", {"customer": 4})
    assert query["pipeline"][0]["$match"] == {"customer_id": 4, "paid": True}
    assert recipes.python("paid_orders", {"customer": 4}) == (
        'frame("orders").filter({"customer_id": 4, "paid": True})'
    )


def test_expanded_recipes_can_be_saved_as_queries():
    store = QueryStore()
    store.save(
        "plans",
        book().expand("top_values", {"collection": "orders", "field": "plan"}),
    )
    assert store.names(user=EVERYONE, on=ALL_COLLECTIONS) == ["plans"]


def test_an_unknown_kind_of_parameter_is_refused():
    with pytest.raises(
        RecipeError, match="unknown parameter kind 'weird'"
    ) as refused:
        Param("metric", "weird")
    assert "collection, field, int, text, unit" in refused.value.beanie_hint


@pytest.mark.parametrize("value", ["", 5, None])
def test_a_text_parameter_must_not_be_empty(value):
    with pytest.raises(MalformedQueryError, match="non-empty text") as refused:
        Param("field_name", "field").check(value, "top")
    assert "not empty" in refused.value.beanie_hint


def test_a_field_and_collection_are_written_without_a_dollar():
    with pytest.raises(
        MalformedQueryError, match="field name is written without a leading"
    ) as bad_field:
        Param("field_name", "field").check("$amount", "top")
    assert "without the $" in bad_field.value.beanie_hint
    with pytest.raises(
        MalformedQueryError,
        match="collection name is written without a leading",
    ) as bad_collection:
        Param("collection", "collection").check("$orders", "top")
    assert "without the $" in bad_collection.value.beanie_hint
    assert Param("label", "text").check("$amount", "top") == "$amount"


@pytest.mark.parametrize("value", [0, -1, True, "3", 1.5])
def test_a_count_parameter_is_a_whole_number_from_one(value):
    with pytest.raises(MalformedQueryError, match="at least 1") as refused:
        Param("count", "int").check(value, "top")
    assert "whole number" in refused.value.beanie_hint


def test_a_unit_parameter_takes_the_known_units_only():
    assert Param("unit", "unit").check("day", "bucket") == "day"
    with pytest.raises(
        MalformedQueryError, match="unit must be one of"
    ) as refused:
        Param("unit", "unit").check("fortnight", "bucket")
    assert "day" in refused.value.beanie_hint


def test_an_undeclared_hole_in_recipe_python_text_is_refused():
    broken = Recipe(
        "broken_recipe",
        "recipe with an undeclared hole",
        (Param("collection", "collection"),),
        {"collection": "{collection}", "pipeline": []},
        python="frame({collection}).limit({undeclared})",
    )
    recipes = RecipeBook()
    recipes.add(broken)
    with pytest.raises(
        RecipeError, match=r"undeclared.*not an argument"
    ) as expand_err:
        recipes.expand("broken_recipe", {"collection": "orders"})
    assert "collection" in expand_err.value.beanie_hint
    with pytest.raises(
        RecipeError, match=r"undeclared.*not an argument"
    ) as python_err:
        recipes.python("broken_recipe", {"collection": "orders"})
    assert "collection" in python_err.value.beanie_hint
