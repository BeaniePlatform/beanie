"""A dict argument of `agg.Op` is read like the other arguments: a field, `Col`
or an expression inside it becomes a reference. Text stays as it is, so
`"$name"` and `"$$value"` written by hand keep working (docs/frame/errors.md
"Your own operators")."""

import json

import pytest

from beanie import Document, agg
from beanie.fields import BeanieObjectId
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Product(Document):
    name: str
    category: str
    price: float
    supplier_id: BeanieObjectId | None = None


@pytest.fixture
async def database():
    async with init(Product) as database:
        yield database


def plain(value):
    return json.loads(json.dumps(value, default=str))


def expr(function):
    return plain(function.expr)


def test_a_col_inside_a_dict_is_a_reference():
    op = agg.Op("$regexFind", {"input": agg.Col("name"), "regex": "[0-9]+"})
    assert expr(op) == {"$regexFind": {"input": "$name", "regex": "[0-9]+"}}


def test_a_model_field_inside_a_dict_is_a_reference(database):
    op = agg.Op("$regexFind", {"input": Product.name, "regex": "a"})
    assert expr(op) == {"$regexFind": {"input": "$name", "regex": "a"}}


def test_an_expression_inside_a_dict_is_compiled():
    op = agg.Op("$regexFind", {"input": agg.Upper("name"), "regex": "A"})
    assert expr(op) == {
        "$regexFind": {"input": {"$toUpper": "$name"}, "regex": "A"}
    }


def test_a_dict_inside_a_dict_and_a_list_inside_a_dict_are_read_too():
    op = agg.Op(
        "$reduce",
        {
            "input": [agg.Col("name"), "x"],
            "initialValue": {"seed": agg.Col("category")},
            "in": {"$concat": ["$$value", "$$this"]},
        },
    )
    assert expr(op) == {
        "$reduce": {
            "input": ["$name", "x"],
            "initialValue": {"seed": "$category"},
            "in": {"$concat": ["$$value", "$$this"]},
        }
    }


def test_text_with_a_dollar_inside_a_dict_stays_as_written():
    op = agg.Op("$regexFind", {"input": "$name", "regex": "$$x"})
    assert expr(op) == {"$regexFind": {"input": "$name", "regex": "$$x"}}


def test_a_dict_without_fields_is_not_changed():
    op = agg.Op("$dateToString", {"format": "%Y", "date": "$day"})
    assert expr(op) == {"$dateToString": {"format": "%Y", "date": "$day"}}


def test_a_window_value_inside_a_dict_is_kept_for_the_frame_step():
    window = agg.Avg("price").over(partition_by="category")
    op = agg.Op("$round", {"value": window})
    assert op.expr["$round"]["value"] is window


def test_the_top_level_rule_for_text_is_not_changed():
    assert expr(agg.Op("$toUpper", "$name")) == {
        "$toUpper": {"$literal": "$name"}
    }


async def test_a_regex_through_op_runs_with_a_col_inside_the_dict(database):
    for name in ("p10", "p2", "none"):
        await Product(name=name, category="c", price=1.0).insert()
    rows = await (
        Frame(Product)
        .with_columns(
            m=agg.Op(
                "$regexFind", {"input": agg.Col("name"), "regex": "[0-9]+"}
            )
        )
        .select("name", num=agg.Col("m.match"))
        .sort("name")
        .to_list()
    )
    assert [(r["name"], r.get("num")) for r in rows] == [
        ("none", None),
        ("p10", "10"),
        ("p2", "2"),
    ]
