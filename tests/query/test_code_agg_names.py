"""The functions of `beanie.agg` that code may use by name (docs/batteries/
admin-data.md "Code instead of a pipeline": the accumulators and the
expression functions of `beanie.agg`; docs/batteries/mcp.md "What the client
gets": the topic `code` of `describe` lists them from the reader itself). The
abstract classes of the module are not names of the code."""

import pytest

from beanie import agg
from beanie.exceptions import CodeError
from beanie.platform.explore._code import read_code, vocabulary

pytestmark = pytest.mark.unit


def test_type_is_a_name_of_the_code():
    query = read_code(
        'frame("readings").group_by(kind=Type("amount")).agg(count=Count())'
    )
    assert query.pipeline[0]["$group"]["_id"] == {"kind": {"$type": "$amount"}}


@pytest.mark.parametrize("name", ["Expression", "Accumulator", "WindowExpr"])
def test_an_abstract_class_of_agg_is_not_a_name_of_the_code(name):
    with pytest.raises(CodeError, match=name):
        read_code(f'frame("readings").with_columns(total={name}("amount"))')


def test_the_vocabulary_lists_type_and_leaves_out_the_abstract_root():
    assert "Expression" in agg.__all__
    assert "Expression" not in vocabulary().functions
    assert "Type" in vocabulary().functions


def test_the_name_agg_gives_the_same_functions_and_refuses_the_others():
    query = read_code(
        'frame("readings").group_by("kind").agg(total=agg.Sum("amount"))'
    )
    assert query.pipeline[0]["$group"]["total"] == {"$sum": "$amount"}
    with pytest.raises(CodeError, match=r"agg\.Expression"):
        read_code(
            'frame("readings").with_columns(total=agg.Expression("amount"))'
        )
