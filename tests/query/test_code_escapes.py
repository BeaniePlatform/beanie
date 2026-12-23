"""Two inputs of a client that once escaped `read_code` as a bare TypeError:
a bool in place of a filter, and a name that is not text (docs/batteries/
admin-data.md "Code instead of a pipeline")."""

import pytest

from beanie.exceptions import BeanieError, CodeError, QueryError
from beanie.platform.explore._code import NamedBuilder, read_code

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("flag", ["True", "False"])
def test_a_bool_as_a_filter_is_a_code_error(flag):
    with pytest.raises(CodeError) as caught:
        read_code(f"frame('orders').filter({flag})", collection="orders")
    assert caught.value.beanie_hint


def test_a_bool_as_a_filter_of_the_builder_is_refused_at_the_call():
    builder = NamedBuilder("orders")
    with pytest.raises(QueryError) as caught:
        builder.filter(True)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("name", ["()", "[]", "{}", "(1, 2)"])
def test_a_name_that_is_not_text_is_a_code_error(name):
    with pytest.raises(BeanieError) as caught:
        read_code(f"frame('orders').count({name})", collection="orders")
    assert isinstance(caught.value, CodeError)
    assert caught.value.beanie_hint
