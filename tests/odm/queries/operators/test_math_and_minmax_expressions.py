"""`Least` and `Greatest` read every argument with `field_ref` (pass `Lit(...)`
for a literal string); `Pow` and `Mod` refuse a `str` as their second argument
with `QueryError`."""

import pytest

from beanie import Document
from beanie.agg import Greatest, Least, Lit, Mod, Pow
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.unit


class Quote(Document):
    price: float = 0.0
    cost: float = 0.0
    cap: float = 0.0
    exponent: int = 2
    divisor: int = 5


@pytest.fixture
async def database():
    async with init(Quote) as database:
        yield database


def test_least_and_greatest_read_all_string_arguments_as_field_refs(database):
    assert Least("price", "cost").expr == {"$min": ["$price", "$cost"]}
    assert Least("price", "cost", "cap").expr == {
        "$min": ["$price", "$cost", "$cap"]
    }
    assert Greatest("price", "cost").expr == {"$max": ["$price", "$cost"]}
    assert Greatest("price", "cost", "cap").expr == {
        "$max": ["$price", "$cost", "$cap"]
    }


def test_least_and_greatest_accept_lit_numbers_field_refs_and_exprs(database):
    assert Least("price", Lit("cost")).expr == {
        "$min": ["$price", {"$literal": "cost"}]
    }
    assert Greatest("price", Lit("cost")).expr == {
        "$max": ["$price", {"$literal": "cost"}]
    }
    assert Least(Quote.price, 10).expr == {"$min": ["$price", 10]}
    assert Greatest(Quote.price, Quote.cost).expr == {
        "$max": ["$price", "$cost"]
    }
    assert Least(Quote.price, Quote.cost + 1).expr == {
        "$min": ["$price", {"$add": ["$cost", 1]}]
    }
    assert Greatest(Quote.price, Quote.cost + 1).expr == {
        "$max": ["$price", {"$add": ["$cost", 1]}]
    }


def test_pow_and_mod_refuse_str_in_second_argument(database):
    with pytest.raises(QueryError, match="exponent") as pow_err:
        Pow(Quote.price, "exponent")
    assert "str" in str(pow_err.value)
    assert "Col(" in pow_err.value.beanie_hint
    assert "number" in pow_err.value.beanie_hint

    with pytest.raises(QueryError, match="divisor") as mod_err:
        Mod(Quote.price, "divisor")
    assert "str" in str(mod_err.value)
    assert "Col(" in mod_err.value.beanie_hint
    assert "number" in mod_err.value.beanie_hint


def test_pow_and_mod_accept_numeric_field_ref_lit_and_expr_arguments(database):
    assert Pow(Quote.price, 2).expr == {"$pow": ["$price", 2]}
    assert Pow("price", 2).expr == {"$pow": ["$price", 2]}
    assert Pow(Quote.price, Quote.exponent).expr == {
        "$pow": ["$price", "$exponent"]
    }
    assert Pow(Quote.price, Lit(2)).expr == {
        "$pow": ["$price", {"$literal": 2}]
    }
    assert Pow(Quote.price, Quote.exponent + 1).expr == {
        "$pow": ["$price", {"$add": ["$exponent", 1]}]
    }

    assert Mod(Quote.price, 5).expr == {"$mod": ["$price", 5]}
    assert Mod("price", 5).expr == {"$mod": ["$price", 5]}
    assert Mod(Quote.price, Quote.divisor).expr == {
        "$mod": ["$price", "$divisor"]
    }
    assert Mod(Quote.price, Lit(5)).expr == {
        "$mod": ["$price", {"$literal": 5}]
    }
    assert Mod(Quote.price, Quote.divisor + 1).expr == {
        "$mod": ["$price", {"$add": ["$divisor", 1]}]
    }
