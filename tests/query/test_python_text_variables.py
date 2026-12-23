"""A MongoDB variable keeps its two dollars in the Python text, and is never
read as the path of a field (docs/batteries/admin-data.md "Code instead of a
pipeline")."""

import pytest

from beanie.platform.explore._python_text import to_python
from beanie.platform.explore._spec import parse_query

pytestmark = pytest.mark.unit


def text_of(pipeline):
    return to_python(
        parse_query({"collection": "orders", "pipeline": pipeline})
    )


@pytest.mark.parametrize("variable", ["$$ROOT", "$$CURRENT.x", "$$value.x"])
def test_group_over_a_variable_keeps_both_dollars(variable):
    pipeline = [
        {"$group": {"_id": "$plan", "best": {"$max": variable}}},
    ]
    text = text_of(pipeline)
    assert variable in text
    assert '"$' + variable.lstrip("$") not in text.replace(variable, "")


def test_group_key_over_a_variable_keeps_both_dollars():
    pipeline = [{"$group": {"_id": {"owner": "$$ROOT"}, "count": {"$sum": 1}}}]
    text = text_of(pipeline)
    assert "$$ROOT" in text
    assert "group_by(owner='$ROOT')" not in text


def test_unwind_of_a_variable_keeps_both_dollars():
    text = text_of([{"$unwind": "$$value.items"}])
    assert "$$value.items" in text
    assert "explode('value.items')" not in text


@pytest.mark.parametrize("path", ["items", "items.sku", "_id"])
def test_unwind_of_a_field_path_is_a_step_over_the_path(path):
    assert text_of([{"$unwind": "$" + path}]) == (
        f'frame("orders").explode("{path}")'
    )
