"""The steps drop, rename, fill_null, with_columns, unique and lookup are
written as steps, not with `raw_stage`, and the code reads back to the stages
it came from. Every text is built again by the real step and compared (the
rule of the printer), so a stage that only looks like one of them stays raw
(docs/batteries/admin-data.md "Code instead of a pipeline")."""

import pytest

from beanie.platform.explore._code import NamedBuilder, read_code
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit


def code_of(stages):
    return to_python(parse_query({"collection": "orders", "pipeline": stages}))


CASES = [
    (lambda: NamedBuilder("orders").drop("rating"), '.drop("rating")'),
    (
        lambda: NamedBuilder("orders").drop("rating", "stock.brand"),
        '.drop("rating", "stock.brand")',
    ),
    (
        lambda: NamedBuilder("orders").rename(rating="stock"),
        '.rename(rating="stock")',
    ),
    (
        lambda: NamedBuilder("orders").rename(rating="stock", brand="created"),
        '.rename(rating="stock", brand="created")',
    ),
    (
        lambda: NamedBuilder("orders").rename(rating="stock", stock="rating"),
        '.rename(rating="stock", stock="rating")',
    ),
    (
        lambda: NamedBuilder("orders").rename(rating="stock").limit(1),
        '.rename(rating="stock").limit(1)',
    ),
    (
        lambda: NamedBuilder("orders").fill_null(rating=0),
        ".fill_null(rating=0)",
    ),
    (
        lambda: NamedBuilder("orders").fill_null(rating="none", stock=None),
        '.fill_null(rating="none", stock=None)',
    ),
    (
        lambda: NamedBuilder("orders").with_columns(score=1),
        ".with_columns(score=1)",
    ),
    (
        lambda: NamedBuilder("orders").with_columns(
            score=1, bonus="text", note=None
        ),
        None,
    ),
    (lambda: NamedBuilder("orders").unique("rating"), '.unique("rating")'),
    (
        lambda: NamedBuilder("orders").unique("rating", "stock.brand"),
        '.unique("rating", "stock.brand")',
    ),
    (
        lambda: NamedBuilder("orders").unique("rating", keep="last"),
        '.unique("rating", keep="last")',
    ),
    (lambda: NamedBuilder("orders").unique(), ".unique()"),
    (
        lambda: NamedBuilder("orders").lookup(
            "customers", left_on="brand", as_="cust"
        ),
        '.lookup("customers", left_on="brand", right_on="_id", as_="cust")',
    ),
    (
        lambda: NamedBuilder("orders").lookup(
            "customers", left_on="brand", right_on="key", as_="cust"
        ),
        'right_on="key"',
    ),
]


@pytest.mark.parametrize("make,expected", CASES)
def test_the_step_is_written_as_a_step_and_reads_back(make, expected):
    stages = make().get_aggregation_pipeline()
    code = code_of(stages)
    assert "raw_stage" not in code
    if expected:
        assert expected in code
    assert read_code(code).pipeline == stages


CROOKED = [
    # a field that is not a plain name cannot be a keyword of the text
    [{"$set": {"a-b": 1}}],
    [{"$set": {"_x": 1}}],
    # a value that no text can stand for (an expression or a reference can,
    # see EXPRESSIONS below)
    [{"$set": {"score": float("inf")}}],
    [{"$set": {"score": {"$add": [1, float("nan")]}}}],
    [{"$set": {"score": {"rating": "$bonus"}}}],
    [{"$set": {"score": "$$ROOT"}}],
    # an unset of something that is not a list of names
    [{"$unset": "rating"}],
    [{"$unset": []}],
    [{"$unset": [1]}],
    # a unique with another row operator, or another replace
    [
        {"$group": {"_id": {"rating": "$rating"}, "row": {"$max": "$$ROOT"}}},
        {"$replaceWith": "$row"},
    ],
    [
        {
            "$group": {
                "_id": {"rating": "$rating"},
                "row": {"$first": "$$ROOT"},
            }
        },
        {"$replaceWith": "$other"},
    ],
    # a lookup with a pipeline of its own
    [
        {
            "$lookup": {
                "from": "brand",
                "localField": "rating",
                "foreignField": "_id",
                "as": "score",
                "pipeline": [{"$limit": 1}],
            }
        }
    ],
]


# a `$set` of an expression or a reference is `with_columns` with the
# expression written as Frame code, and it reads back to the same stage; a
# rename whose old name is read twice is two references.
EXPRESSIONS = [
    [{"$set": {"score": "$bonus"}}],
    [{"$set": {"score": {"$add": [1, 2]}}}],
    [{"$set": {"rating": "$score", "stock": "$score"}}],
]


@pytest.mark.parametrize("stages", EXPRESSIONS)
def test_a_set_of_an_expression_is_written_and_reads_back(stages):
    text = code_of(stages)
    assert "raw_stage" not in text
    assert read_code(text).pipeline == stages


@pytest.mark.parametrize("stages", CROOKED)
def test_a_stage_that_only_looks_like_the_step_stays_raw(stages):
    code = code_of(stages)
    assert "raw_stage" in code


def test_a_stage_after_a_rename_is_not_taken_into_it():
    stages = (
        NamedBuilder("orders")
        .rename(rating="stock")
        .get_aggregation_pipeline()
    )
    stages = [*stages, {"$unset": ["zzz"]}]
    code = code_of(stages)
    assert '.rename(rating="stock")' in code
    assert '.drop("zzz")' in code
