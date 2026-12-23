"""A stage from a client that is crooked in a way a recogniser of
`to_python` did not expect (a wrong type in a place it reads, a number that
the Frame step refuses) is written with `raw_stage`. It never raises: the
text is shown to the client before the query runs (docs/batteries/mcp.md
"What the client gets")."""

import pytest

from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit

SORT = {"placed": 1}

CROOKED = {
    "fill: direction is an object": [
        {
            "$fill": {
                "sortBy": {"day": {"score": 1}},
                "output": {"fee": {"method": "locf"}},
            }
        }
    ],
    "fill: direction is null": [
        {
            "$fill": {
                "sortBy": {"day": None},
                "output": {"fee": {"method": "locf"}},
            }
        }
    ],
    "fill: direction is text": [
        {
            "$fill": {
                "sortBy": {"day": "up"},
                "output": {"fee": {"method": "locf"}},
            }
        }
    ],
    "moving: alpha above 1": [
        {
            "$setWindowFields": {
                "sortBy": SORT,
                "output": {
                    "mean": {"$expMovingAvg": {"input": "$score", "alpha": 5}}
                },
            }
        }
    ],
    "moving: N is a list": [
        {
            "$setWindowFields": {
                "sortBy": SORT,
                "output": {
                    "mean": {"$expMovingAvg": {"input": "$score", "N": [1]}}
                },
            }
        }
    ],
    "group: id is a number": [{"$group": {"_id": 5, "tally": {"$sum": 1}}}],
    "densify: step is text": [
        {
            "$densify": {
                "field": "updated",
                "range": {"step": "score", "bounds": "full"},
            }
        }
    ],
}


@pytest.mark.parametrize("stages", CROOKED.values(), ids=CROOKED.keys())
def test_a_crooked_stage_is_written_with_raw_stage(stages):
    text = to_python(parse_query({"collection": "brand", "pipeline": stages}))
    assert ".raw_stage(" in text
