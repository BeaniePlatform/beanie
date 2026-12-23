"""The hints of the code reader for what a small model gets wrong: the answer
says where the thing goes and how to write it (docs/batteries/mcp.md "What the
client gets": the `code` of the `query` tool)."""

import pytest

from beanie.exceptions import QueryError
from beanie.platform.explore._code import read_code

pytestmark = pytest.mark.unit


def test_agg_on_a_frame_says_where_agg_goes_and_how_to_total_all_rows():
    with pytest.raises(QueryError) as caught:
        read_code(
            'frame("orders").filter({"status": "paid"}).agg(orders=Count())'
        )
    hint = str(caught.value.beanie_hint)
    assert "group_by" in hint
    assert "group_by().agg" in hint


def test_the_filter_operator_size_says_how_to_get_an_array_length():
    with pytest.raises(QueryError) as caught:
        read_code(
            'frame("orders").group_by(lines=Size("items")).agg(orders=Count())'
        )
    assert "agg.Size" in str(caught.value.beanie_hint)
    query = read_code(
        'frame("orders").group_by(lines=agg.Size("items")).agg(orders=Count())'
    )
    assert query.pipeline[0]["$group"]["_id"] == {"lines": {"$size": "$items"}}


@pytest.mark.parametrize(
    "source",
    [
        'frame("orders").group_by("status").agg(_id=First("_id"))',
        'frame("orders").with_columns(_id=col("number"))',
    ],
)
def test_a_column_named_like_the_id_is_refused_with_a_hint(source):
    with pytest.raises(QueryError) as caught:
        read_code(source)
    assert "starts with an underscore" in str(caught.value.beanie_hint)
    assert "order_id" in str(caught.value.beanie_hint)


def test_an_agg_name_that_does_not_exist_suggests_one():
    with pytest.raises(QueryError) as caught:
        read_code('frame("orders").with_columns(shout=agg.Uper(col("name")))')
    assert "Upper" in str(caught.value.beanie_hint)


@pytest.mark.parametrize("step", ["join", "lookup"])
def test_a_frame_with_steps_cannot_be_the_other_side(step):
    with pytest.raises(QueryError) as caught:
        read_code(
            f'frame("orders").{step}(frame("customers").limit(3), '
            'left_on="customer_id")'
        )
    assert "collection name" in str(caught.value.beanie_hint)
