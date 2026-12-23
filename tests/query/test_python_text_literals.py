"""`literal` writes a JSON-like value as Python text with double quotes
(docs/batteries/admin-data.md "Code instead of a pipeline"): the text of every
value in the code that stands for a pipeline."""

import datetime as dt
from decimal import Decimal

import pytest

from beanie.platform.explore._python_text import literal

pytestmark = pytest.mark.unit


def test_values_that_are_not_json_are_written_with_their_repr():
    assert literal(dt.datetime(2026, 11, 25, tzinfo=dt.UTC)).startswith(
        "datetime.datetime("
    )
    assert literal(Decimal("1.5")) == "Decimal('1.5')"


def test_lists_and_tuples_are_lists_and_objects_keep_their_key_order():
    assert (
        literal({"plan": [1, (2, 3)], "owner": None})
        == '{"plan": [1, [2, 3]], "owner": None}'
    )


@pytest.mark.parametrize(
    "value,text",
    [
        (True, "True"),
        (False, "False"),
        (None, "None"),
        (5, "5"),
        (1.5, "1.5"),
        ("café", '"café"'),
        ('say "hi"', '"say \\"hi\\""'),
    ],
)
def test_a_plain_value_is_written_as_python(value, text):
    assert literal(value) == text


def test_a_string_with_no_utf8_form_is_written_as_an_escape():
    assert literal("a\ud800b") == '"a\\ud800b"'
