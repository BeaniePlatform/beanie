"""The count of a recipe above the int64 range of BSON is refused with the
name of the argument (the other int64 rows are in test_spec_int64.py and
test_code_int64.py)."""

import pytest

from beanie.exceptions import MalformedQueryError
from beanie.platform.explore._recipes import builtin_recipes

pytestmark = pytest.mark.unit

BIGGEST = 2**63 - 1
TOO_BIG = 2**63


def test_the_recipe_count_above_int64_is_refused():
    args = {"collection": "orders", "field": "plan", "n": TOO_BIG}
    with pytest.raises(MalformedQueryError, match="n"):
        builtin_recipes().expand("top_values", args)


def test_the_recipe_count_at_int64_is_accepted():
    args = {"collection": "orders", "field": "plan", "n": BIGGEST}
    query = builtin_recipes().expand("top_values", args)
    assert {"$limit": BIGGEST} in query["pipeline"]
