"""The steps the code reader accepts are the steps of Frame (docs/batteries/
mcp.md "What the client gets": the `describe` topic `code` lists them): a step
is allowed, and listed by the vocabulary, when Frame has it, except the ones
that code may not call."""

import pytest

from beanie.exceptions import CodeError
from beanie.platform.explore._code import read_code, vocabulary

pytestmark = pytest.mark.unit


def test_filter_is_a_step_and_raw_stage_is_not():
    assert read_code('frame("orders").filter({"plan": "pro"})').pipeline
    with pytest.raises(CodeError) as caught:
        read_code('frame("orders").raw_stage({"$match": {}})')
    assert caught.value.beanie_hint


def test_the_vocabulary_lists_the_steps_in_order():
    steps = vocabulary().steps
    assert list(steps) == sorted(steps)
    assert "filter" in steps
    assert "raw_stage" not in steps


STEPS = [
    "backward_fill",
    "bucket",
    "concat",
    "count",
    "densify",
    "describe",
    "distinct",
    "drop",
    "drop_nulls",
    "explode",
    "facet",
    "fill_null",
    "filter",
    "forward_fill",
    "group_by",
    "join",
    "limit",
    "lookup",
    "pivot",
    "rename",
    "sample",
    "select",
    "skip",
    "sort",
    "time_bucket",
    "top",
    "union",
    "unique",
    "unpivot",
    "with_columns",
]
NOT_STEPS = ["raw_stage", "explain", "clear_sort", "head", "tail"]


def test_the_steps_of_the_code_form_are_this_list():
    # The allowlist of the code language, written out: a new step of Frame is
    # in the language by default, so adding to this list is a conscious edit.
    assert list(vocabulary().steps) == STEPS


@pytest.mark.parametrize("name", NOT_STEPS)
def test_a_method_that_code_may_not_call_is_refused(name):
    with pytest.raises(CodeError, match="is not allowed"):
        read_code(f'frame("orders").{name}()')
    assert name not in vocabulary().steps


@pytest.mark.parametrize("name", STEPS)
def test_a_step_is_never_refused_as_a_name(name):
    try:
        read_code(f'frame("orders").{name}()')
    except CodeError as error:
        assert "is not allowed" not in str(error)
