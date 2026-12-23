"""The element operators `Exists` and `Type` and the evaluation operators
`Expr`, `JsonSchema`, `Mod`, `RegEx` and `Text`: the dictionary each one
compiles to (docs/odm/operators.md)."""

import pytest

from beanie import Document, operators
from beanie.operators import Exists, Expr, JsonSchema, Mod, RegEx, Text, Type
from tests.support.database import init

pytestmark = pytest.mark.feature


class Item(Document):
    name: str
    price: int = 0


@pytest.fixture
async def database():
    async with init(Item) as database:
        yield database


def test_exists_builds_true_or_false_and_defaults_to_true(database):
    q = Exists(Item.price, True)
    assert q == {"price": {"$exists": True}}

    q = Exists(Item.price, False)
    assert q == {"price": {"$exists": False}}

    q = Exists(Item.price)
    assert q == {"price": {"$exists": True}}


def test_type_builds_its_expression(database):
    q = Type(Item.price, "smth")
    assert q == {"price": {"$type": "smth"}}


def test_expr_builds_an_expr_expression(database):
    q = Expr({"a": "B"})
    assert q == {"$expr": {"a": "B"}}


def test_json_schema_builds_its_expression(database):
    q = JsonSchema({"a": "B"})
    assert q == {"$jsonSchema": {"a": "B"}}


def test_mod_builds_divisor_and_remainder(database):
    q = Mod(Item.price, 3, 2)
    assert q == {"price": {"$mod": [3, 2]}}


def test_regex_with_and_without_options(database):
    q = RegEx(Item.price, "smth")
    assert q == {"price": {"$regex": "smth"}}

    q = RegEx(Item.price, "smth", "options")
    assert q == {"price": {"$regex": "smth", "$options": "options"}}


def test_text_search_flags_and_language(database):
    q = Text("archival manuscript")
    assert q == {
        "$text": {
            "$search": "archival manuscript",
            "$caseSensitive": False,
            "$diacriticSensitive": False,
        }
    }

    q = Text("archival manuscript", case_sensitive=True)
    assert q == {
        "$text": {
            "$search": "archival manuscript",
            "$caseSensitive": True,
            "$diacriticSensitive": False,
        }
    }

    q = Text("archival manuscript", diacritic_sensitive=True)
    assert q == {
        "$text": {
            "$search": "archival manuscript",
            "$caseSensitive": False,
            "$diacriticSensitive": True,
        }
    }

    q = Text("archival manuscript", diacritic_sensitive=None)
    assert q == {
        "$text": {
            "$search": "archival manuscript",
            "$caseSensitive": False,
        }
    }
    assert "$diacriticSensitive" not in q["$text"]

    q = Text("archival manuscript", language="french")
    assert q == {
        "$text": {
            "$search": "archival manuscript",
            "$language": "french",
            "$caseSensitive": False,
            "$diacriticSensitive": False,
        }
    }


def test_where_operator_was_removed(database):
    """`$where` runs its argument as arbitrary server-side JavaScript, making
    it a remote-code-execution vector whenever that string comes from anything
    a user controls: the `Where` operator was removed, not deprecated."""
    assert not hasattr(operators, "Where")
    assert "Where" not in operators.__all__
