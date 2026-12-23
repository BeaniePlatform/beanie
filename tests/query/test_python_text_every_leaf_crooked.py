"""`to_python` shows a pipeline of a client before the query runs,
so a crooked stage must never come out of it as a bare built-in error (a
TypeError, ValueError, KeyError or AttributeError of a recogniser): the result
is a text, or a Beanie error. Every leaf of each valid stage below is
replaced, one at a time, by each value of CROOKED_VALUES."""

import copy
from typing import Any

import pytest

from beanie.exceptions import BeanieError
from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit

SORT = {"updated": 1}
VALID_STAGES: dict[str, list[dict[str, Any]]] = {
    "count": [{"$count": "tally"}],
    "match": [{"$match": {"rating": {"$gt": 1}}}],
    "sort": [{"$sort": {"rating": 1, "stock": -1}}],
    "limit": [{"$limit": 5}],
    "skip": [{"$skip": 5}],
    "project": [{"$project": {"rating": 1, "stock": 0}}],
    "unwind": [{"$unwind": "$rating"}],
    "add_fields": [{"$addFields": {"score": {"$add": ["$rating", 1]}}}],
    "group": [
        {
            "$group": {
                "_id": "$rating",
                "tally": {"$sum": 1},
                "mean": {"$max": "$stock"},
                "segment": {"$push": "$brand"},
            }
        }
    ],
    "lookup": [
        {
            "$lookup": {
                "from": "other",
                "localField": "rating",
                "foreignField": "stock",
                "as": "joined",
            }
        }
    ],
    "window": [
        {
            "$setWindowFields": {
                "partitionBy": "$segment",
                "sortBy": SORT,
                "output": {
                    "subtotal": {
                        "$sum": "$score",
                        "window": {"documents": ["unbounded", "current"]},
                    }
                },
            }
        }
    ],
    "moving": [
        {
            "$setWindowFields": {
                "sortBy": SORT,
                "output": {
                    "mean": {"$expMovingAvg": {"input": "$score", "N": 3}}
                },
            }
        }
    ],
    "fill": [
        {
            "$fill": {
                "sortBy": {"rating": 1},
                "output": {"fee": {"method": "locf"}},
            }
        }
    ],
    "densify": [
        {
            "$densify": {
                "field": "updated",
                "range": {"step": 1, "bounds": "full"},
            }
        }
    ],
}
CROOKED_VALUES: list[Any] = [
    None,
    "x",
    "$x",
    0,
    -1,
    1.5,
    2**70,
    True,
    [],
    [1],
    [[]],
    {},
    {"a": None},
    {"": 1},
    {"$x": 1},
]


def mutations(value: Any):
    """`value` with one leaf (or one inner node) replaced by each crooked
    value."""
    for crooked in CROOKED_VALUES:
        yield copy.deepcopy(crooked)
    if isinstance(value, dict):
        for key in value:
            for changed in mutations(value[key]):
                yield {**value, key: changed}
    elif isinstance(value, list):
        for position in range(len(value)):
            for changed in mutations(value[position]):
                yield [*value[:position], changed, *value[position + 1 :]]


def cases():
    for name, stages in VALID_STAGES.items():
        for stage in stages:
            (operator,) = stage
            for changed in mutations(stage[operator]):
                yield name, [{operator: changed}]


@pytest.mark.parametrize("name", VALID_STAGES)
def test_a_crooked_leaf_gives_a_text_or_a_beanie_error(name):
    stages_of_name = [stages for n, stages in cases() if n == name]
    assert stages_of_name
    escaped: list[str] = []
    for stages in stages_of_name:
        try:
            to_python(parse_query({"collection": "brand", "pipeline": stages}))
        except BeanieError:
            continue
        except Exception as error:
            escaped.append(f"{type(error).__name__}: {error} <- {stages}")
    assert not escaped, f"{len(escaped)} escaped, first: {escaped[:3]}"
